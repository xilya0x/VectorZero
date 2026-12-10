"""Download and prepare a detector ONNX file from inside the app or the CLI.

Writes models/yolov8n_int8.onnx (and a class-name sidecar for the aerial model).
Extra packages (ultralytics, huggingface_hub, onnx) are installed only when asked.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("v0gis.model")

ROOT = Path(__file__).resolve().parent
MODELS = ROOT / "models"
TARGET = MODELS / "yolov8n_int8.onnx"
COCO_TARGET = MODELS / "yolov8n_coco_int8.onnx"
TMP = MODELS / "_prepare_tmp"

HF_REPO = "bluelabel/satellite-equipment-detection-yolov8n-vhr10"
HF_FILE = "best.pt"
VHR10_NAMES = [
    "airplane", "ship", "storage_tank", "baseball_diamond", "tennis_court",
    "basketball_court", "ground_track_field", "harbor", "bridge", "vehicle",
]

LogFn = Callable[[str], None]


def missing_packages(coco: bool) -> list[str]:
    """Import names that are not installed. coco skips Hugging Face."""
    needed = [("ultralytics", "ultralytics"), ("onnx", "onnx")]
    if not coco:
        needed.append(("huggingface_hub", "huggingface_hub"))
    missing = []
    for mod, pkg in needed:
        try:
            __import__(mod)
        except ImportError:
            missing.append(pkg)
    return missing


def install_packages(packages: list[str], on_log: Optional[LogFn] = None) -> None:
    if not packages:
        return
    _say(on_log, "Installing " + ", ".join(packages))
    subprocess.check_call(
        [sys.executable, "-m", "pip", "install", *packages, "-q"],
        stdin=subprocess.DEVNULL,
    )


def prepare_model(
    *,
    coco: bool = False,
    skip_quant: bool = False,
    install_deps: bool = False,
    on_log: Optional[LogFn] = None,
) -> Path:
    """Download, export, and quantize the default detector. Returns the ONNX path."""
    missing = missing_packages(coco)
    if missing and not install_deps:
        raise RuntimeError(
            "Missing packages: " + ", ".join(missing)
            + ". Install them from the app prompt, or run: pip install " + " ".join(missing)
        )
    if missing:
        install_packages(missing, on_log)

    MODELS.mkdir(parents=True, exist_ok=True)
    target = COCO_TARGET if coco else TARGET
    if TMP.exists():
        shutil.rmtree(TMP)
    TMP.mkdir()
    try:
        if coco:
            _say(on_log, "Exporting stock YOLOv8n (COCO) to ONNX…")
            float_onnx = _export_coco()
            names = None
        else:
            _say(on_log, f"Downloading {HF_REPO} …")
            pt = _download_hf(TMP)
            _say(on_log, "Exporting aerial weights to ONNX…")
            float_onnx = TMP / "aerial.onnx"
            _export_onnx(pt, float_onnx, on_log)
            names = VHR10_NAMES
        if skip_quant:
            _say(on_log, "Copying float32 ONNX into models/")
            shutil.copy2(float_onnx, target)
        else:
            _say(on_log, "Quantizing to INT8 (CPU)…")
            _quantize(float_onnx, target)
        if names:
            _write_names(target, names)
            _say(on_log, f"Class names written next to {target.name}")
        _say(on_log, f"Model ready: {target}")
        return target
    finally:
        if TMP.exists():
            shutil.rmtree(TMP, ignore_errors=True)


def _say(on_log: Optional[LogFn], message: str) -> None:
    log.info(message)
    if on_log is not None:
        on_log(message)


def _run(cmd: list[str], on_log: Optional[LogFn] = None) -> None:
    _say(on_log, "+ " + " ".join(str(c) for c in cmd))
    subprocess.check_call(cmd, stdin=subprocess.DEVNULL)


def _download_hf(dest: Path) -> Path:
    from huggingface_hub import hf_hub_download

    path = hf_hub_download(repo_id=HF_REPO, filename=HF_FILE, local_dir=str(dest))
    return Path(path)


def _export_onnx(pt_path: Path, onnx_path: Path, on_log: Optional[LogFn] = None) -> None:
    yolo = shutil.which("yolo")
    if yolo:
        _run([yolo, "export", f"model={pt_path}", "format=onnx", "imgsz=640", "simplify=True", "opset=17"], on_log)
    else:
        code = (
            "from ultralytics import YOLO; "
            f"YOLO(r'{pt_path}').export(format='onnx', imgsz=640, simplify=True, opset=17)"
        )
        _run([sys.executable, "-c", code], on_log)
    produced = pt_path.with_suffix(".onnx")
    if not produced.is_file():
        produced = Path.cwd() / pt_path.with_suffix(".onnx").name
    if not produced.is_file():
        found = list(Path.cwd().rglob(pt_path.with_suffix(".onnx").name))
        if found:
            produced = found[0]
    if not produced.is_file():
        raise FileNotFoundError(f"ONNX export did not produce a file near {pt_path}")
    onnx_path.parent.mkdir(parents=True, exist_ok=True)
    if produced.resolve() != onnx_path.resolve():
        shutil.move(str(produced), str(onnx_path))


def _export_coco() -> Path:
    yolo = shutil.which("yolo")
    if yolo:
        _run([yolo, "export", "model=yolov8n.pt", "format=onnx", "imgsz=640", "simplify=True", "opset=17"])
    else:
        _run([
            sys.executable, "-c",
            "from ultralytics import YOLO; YOLO('yolov8n.pt').export(format='onnx', imgsz=640, simplify=True, opset=17)",
        ])
    onnx_src = Path("yolov8n.onnx")
    if not onnx_src.is_file():
        onnx_src = Path.cwd() / "yolov8n.onnx"
    if not onnx_src.is_file():
        raise FileNotFoundError("COCO export did not produce yolov8n.onnx")
    dest = TMP / "yolov8n.onnx"
    shutil.move(str(onnx_src), str(dest))
    return dest


def _quantize(src: Path, dst: Path) -> None:
    sys.path.insert(0, str(ROOT))
    from ai_worker import quantize_to_int8

    quantize_to_int8(str(src), str(dst))


def _write_names(dst: Path, names: list[str]) -> None:
    side = dst.with_suffix(dst.suffix + ".names.json")
    side.write_text(json.dumps(dict(enumerate(names)), indent=2), encoding="utf-8")



def prepare_smart_pack(
    *,
    install_deps: bool = False,
    on_log: Optional[LogFn] = None,
    prefer_fp32: bool = False,
) -> list[Path]:
    """Download aerial VHR-10 + COCO helper for multi-model voting.

    Returns list of ready ONNX paths. Aerial is primary; COCO breaks ties
    on mixed imagery and is demoted by family priority when it says *car*.
    """
    out: list[Path] = []
    _say(on_log, "Smart pack: aerial satellite detector…")
    aerial = prepare_model(
        coco=False,
        install_deps=install_deps,
        on_log=on_log,
        skip_quant=prefer_fp32,
    )
    out.append(Path(aerial))
    _say(on_log, "Smart pack: COCO helper for ensemble voting…")
    try:
        coco_path = prepare_model(
            coco=True,
            install_deps=False,  # deps already in if aerial installed them
            on_log=on_log,
            skip_quant=False,
        )
        out.append(Path(coco_path))
    except Exception as exc:
        _say(on_log, f"COCO helper skipped: {exc}")
    _say(on_log, f"Smart pack ready ({len(out)} model(s)). Enable Multi-model scan.")
    return out
