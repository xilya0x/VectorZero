"""Secure local storage and Kill-Switch for VectorZero.

* SQLite database accessed through a repository pattern (scans, detections,
  measurements, logs, prefs).
* Everything lives under one dedicated "vault root" directory that carries a
  marker file; the wipe routine refuses to touch any directory without it.
* Temporary and cache paths (TMPDIR/TEMP/TMP, GDAL's CPL_TMPDIR, the Python
  ``tempfile`` module and, on Linux, XDG_CACHE_HOME) are redirected into the
  vault while it is open, so the Kill-Switch also removes them. SQLite itself
  keeps temp tables in memory (``temp_store=MEMORY``) and never spills to disk.
* ``Vault.wipe()`` is the Kill-Switch: it closes the database, overwrites every
  file in the vault (database, WAL/SHM/journal, cache, tmp) with zeros, fsyncs,
  truncates, renames to a random name, unlinks, then removes the directories.
* The database is plain SQLite with ``secure_delete=ON`` (no SQLCipher: its
  native build is not available as a portable wheel on all three desktop OSes).

Caveat (inherent to software-level erasure): on SSDs with wear levelling,
copy-on-write / journaling filesystems or snapshots, overwritten blocks may
survive elsewhere on the medium. For strong guarantees pair this with
full-disk encryption; destroying the key is then the real cryptographic erase.
Files written by the OS outside the vault (for example the macOS Qt cache in
~/Library/Caches) cannot be redirected by environment variables.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import sqlite3
import stat
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator, Optional, Sequence

log = logging.getLogger("v0gis.vault")

MARKER_NAME = ".v0gis_vault"
DB_NAME = "vault.db"
CACHE_NAME = "cache"
TMP_NAME = "tmp"
_TEMP_ENV_VARS = ("TMPDIR", "TEMP", "TMP", "CPL_TMPDIR")
_CHUNK = 1 << 20
_ZERO = memoryview(bytes(_CHUNK))

SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    source_path     TEXT,
    model           TEXT,
    target_filter   TEXT,
    params          TEXT,
    status          TEXT NOT NULL DEFAULT 'running',
    tiles_scanned   INTEGER NOT NULL DEFAULT 0,
    detection_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS detections (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id       INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    created_at    TEXT NOT NULL,
    class_id      INTEGER,
    label         TEXT NOT NULL,
    confidence    REAL,
    lat           REAL,
    lon           REAL,
    utm_easting   REAL,
    utm_northing  REAL,
    utm_zone      TEXT,
    px_x1 REAL, px_y1 REAL, px_x2 REAL, px_y2 REAL
);
CREATE INDEX IF NOT EXISTS idx_detections_scan ON detections(scan_id);
CREATE TABLE IF NOT EXISTS logs (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id INTEGER,
    ts      TEXT NOT NULL,
    level   TEXT NOT NULL,
    message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_logs_scan ON logs(scan_id);
CREATE TABLE IF NOT EXISTS measurements (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id    INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    kind       TEXT NOT NULL,
    label      TEXT NOT NULL,
    lat        REAL,
    lon        REAL,
    length_m   REAL,
    width_m    REAL,
    height_m   REAL,
    confidence REAL,
    data       TEXT
);
CREATE INDEX IF NOT EXISTS idx_measurements_scan ON measurements(scan_id);
CREATE TABLE IF NOT EXISTS prefs (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class VaultError(Exception):
    """Generic vault failure."""


class VaultClosedError(VaultError):
    """The vault database is closed (for example after a wipe)."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def default_root() -> Path:
    env = os.environ.get("V0GIS_HOME")
    return Path(env) if env else Path.home() / ".v0gis"


# --------------------------------------------------------------------------- #
# Secure wipe primitives
# --------------------------------------------------------------------------- #
@dataclass
class WipeReport:
    files_wiped: int = 0
    bytes_zeroed: int = 0
    dirs_removed: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.errors

    def summary(self) -> str:
        state = "clean" if self.clean else f"{len(self.errors)} error(s)"
        return (
            f"{self.files_wiped} file(s), {self.bytes_zeroed} byte(s) zeroed, "
            f"{self.dirs_removed} dir(s) removed - {state}"
        )


def _shred_file(path: str, passes: int = 1) -> int:
    """Overwrite ``path`` with zeros, fsync, truncate, rename randomly, unlink."""
    try:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    except OSError:
        pass
    size = os.path.getsize(path)
    with open(path, "r+b", buffering=0) as fh:
        for _ in range(max(1, passes)):
            fh.seek(0)
            remaining = size
            while remaining > 0:
                n = min(_CHUNK, remaining)
                written = fh.write(_ZERO[:n])
                if not written:
                    raise OSError(f"short write while wiping {path}")
                remaining -= written
            fh.flush()
            os.fsync(fh.fileno())
        fh.truncate(0)
        fh.flush()
        os.fsync(fh.fileno())
    scrambled = os.path.join(os.path.dirname(path), secrets.token_hex(12))
    os.replace(path, scrambled)
    os.remove(scrambled)
    return size


def _wipe_one(path: str, passes: int, report: WipeReport) -> None:
    try:
        if os.path.islink(path):
            os.unlink(path)
            return
        report.bytes_zeroed += _shred_file(path, passes)
        report.files_wiped += 1
    except FileNotFoundError:
        return
    except OSError as exc:
        report.errors.append(f"{path}: {exc}")


def _wipe_tree(path: Path, passes: int, report: WipeReport, keep_root_marker: bool = False) -> None:
    """Shred every file below ``path`` and remove the directories."""
    if path.is_symlink() or path.is_file():
        _wipe_one(str(path), passes, report)
        return
    if not path.is_dir():
        return
    marker = str(path / MARKER_NAME)
    for dirpath, dirnames, filenames in os.walk(path, topdown=False, followlinks=False):
        for name in filenames:
            full = os.path.join(dirpath, name)
            if keep_root_marker and full == marker:
                continue
            _wipe_one(full, passes, report)
        for name in dirnames:
            full = os.path.join(dirpath, name)
            try:
                if os.path.islink(full):
                    os.unlink(full)
                else:
                    os.rmdir(full)
                    report.dirs_removed += 1
            except FileNotFoundError:
                pass
            except OSError as exc:
                report.errors.append(f"{full}: {exc}")


def wipe_vault_dir(root: Path | str, passes: int = 1) -> WipeReport:
    """Securely destroy a vault directory. Refuses directories lacking the marker."""
    root = Path(root)
    report = WipeReport()
    if not root.exists():
        return report
    if not (root / MARKER_NAME).is_file():
        raise VaultError(f"{root} is not a V0-GIS vault (marker file missing); refusing to wipe")
    _wipe_tree(root, passes, report, keep_root_marker=True)
    _wipe_one(str(root / MARKER_NAME), passes, report)
    try:
        os.rmdir(root)
        report.dirs_removed += 1
    except OSError as exc:
        report.errors.append(f"{root}: {exc}")
    return report


# --------------------------------------------------------------------------- #
# Database wrapper
# --------------------------------------------------------------------------- #
class Database:
    """Thread-safe SQLite connection with a single re-entrant lock."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None

    def open(self) -> None:
        with self._lock:
            if self._conn is not None:
                return
            conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA secure_delete=ON")
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.executescript(SCHEMA)
            self._conn = conn
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def _require(self) -> sqlite3.Connection:
        if self._conn is None:
            raise VaultClosedError("vault database is closed")
        return self._conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")

    def execute(self, sql: str, params: Sequence = ()) -> int:
        with self.transaction() as conn:
            return conn.execute(sql, params).lastrowid or 0

    def executemany(self, sql: str, rows: Iterable[Sequence]) -> int:
        with self.transaction() as conn:
            return conn.executemany(sql, rows).rowcount

    def query(self, sql: str, params: Sequence = ()) -> list[dict]:
        with self._lock:
            conn = self._require()
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def close(self) -> None:
        with self._lock:
            if self._conn is None:
                return
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            try:
                self._conn.close()
            finally:
                self._conn = None


# --------------------------------------------------------------------------- #
# Repositories
# --------------------------------------------------------------------------- #
class _Repository:
    def __init__(self, db: Database):
        self._db = db


class ScanRepository(_Repository):
    def create(self, source_path: str, model: str, target_filter: str, params: dict) -> int:
        return self._db.execute(
            "INSERT INTO scans(started_at, source_path, model, target_filter, params, status) "
            "VALUES (?,?,?,?,?, 'running')",
            (utc_now(), source_path, model, target_filter, json.dumps(params, default=str)),
        )

    def finish(self, scan_id: int, status: str, tiles_scanned: int, detection_count: int) -> None:
        self._db.execute(
            "UPDATE scans SET finished_at=?, status=?, tiles_scanned=?, detection_count=? WHERE id=?",
            (utc_now(), status, tiles_scanned, detection_count, scan_id),
        )

    def get(self, scan_id: int) -> Optional[dict]:
        rows = self._db.query("SELECT * FROM scans WHERE id=?", (scan_id,))
        return rows[0] if rows else None

    def recent(self, limit: int = 50) -> list[dict]:
        return self._db.query("SELECT * FROM scans ORDER BY id DESC LIMIT ?", (limit,))


class DetectionRepository(_Repository):
    _INSERT = (
        "INSERT INTO detections(scan_id, created_at, class_id, label, confidence, lat, lon, "
        "utm_easting, utm_northing, utm_zone, px_x1, px_y1, px_x2, px_y2) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
    )

    def add_many(self, scan_id: int, rows: Iterable[dict]) -> int:
        now = utc_now()
        payload = [
            (
                scan_id, now, r["class_id"], r["label"], r["confidence"], r["lat"], r["lon"],
                r["utm_easting"], r["utm_northing"], r["utm_zone"],
                r["px_x1"], r["px_y1"], r["px_x2"], r["px_y2"],
            )
            for r in rows
        ]
        if not payload:
            return 0
        self._db.executemany(self._INSERT, payload)
        return len(payload)

    def for_scan(self, scan_id: int) -> list[dict]:
        return self._db.query("SELECT * FROM detections WHERE scan_id=? ORDER BY confidence DESC", (scan_id,))

    def recent(self, limit: int = 200) -> list[dict]:
        return self._db.query("SELECT * FROM detections ORDER BY id DESC LIMIT ?", (limit,))


class MeasurementRepository(_Repository):
    """Derived measurements (heights, footprints) attached to a scan."""

    _INSERT = (
        "INSERT INTO measurements(scan_id, created_at, kind, label, lat, lon, length_m, width_m, "
        "height_m, confidence, data) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
    )

    def add_many(self, scan_id: int, rows: Iterable[dict]) -> int:
        now = utc_now()
        payload = [
            (
                scan_id, now, r["kind"], r["label"], r.get("lat"), r.get("lon"),
                r.get("length_m"), r.get("width_m"), r.get("height_m"), r.get("confidence"),
                json.dumps(r.get("data") or {}, default=str),
            )
            for r in rows
        ]
        if not payload:
            return 0
        self._db.executemany(self._INSERT, payload)
        return len(payload)

    def for_scan(self, scan_id: int) -> list[dict]:
        return self._db.query("SELECT * FROM measurements WHERE scan_id=? ORDER BY id", (scan_id,))

    def recent(self, limit: int = 200) -> list[dict]:
        return self._db.query("SELECT * FROM measurements ORDER BY id DESC LIMIT ?", (limit,))


class PrefRepository(_Repository):
    """Tiny key/value store so UI settings also live (and die) inside the vault."""

    def get(self, key: str, default: Optional[str] = None) -> Optional[str]:
        rows = self._db.query("SELECT value FROM prefs WHERE key=?", (key,))
        return rows[0]["value"] if rows else default

    def set(self, key: str, value: str) -> None:
        self._db.execute(
            "INSERT INTO prefs(key, value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )


class LogRepository(_Repository):
    def add(self, scan_id: Optional[int], level: str, message: str) -> None:
        self._db.execute(
            "INSERT INTO logs(scan_id, ts, level, message) VALUES (?,?,?,?)",
            (scan_id, utc_now(), level.upper(), message),
        )

    def for_scan(self, scan_id: int) -> list[dict]:
        return self._db.query("SELECT * FROM logs WHERE scan_id=? ORDER BY id", (scan_id,))

    def recent(self, limit: int = 200) -> list[dict]:
        return self._db.query("SELECT * FROM logs ORDER BY id DESC LIMIT ?", (limit,))


# --------------------------------------------------------------------------- #
# Facade
# --------------------------------------------------------------------------- #
class Vault:
    """Owns the vault directory, the database, the cache and the Kill-Switch."""

    def __init__(self, root: Path | str | None = None, wipe_passes: int = 1, redirect_temp: bool = True):
        self.root = Path(root) if root else default_root()
        self.cache_dir = self.root / CACHE_NAME
        self.tmp_dir = self.root / TMP_NAME
        self._passes = wipe_passes
        self._extra_paths: list[Path] = []
        self._wipe_lock = threading.Lock()
        self._saved_env: dict[str, Optional[str]] = {}
        self._saved_tempdir: Optional[str] = None
        self._redirected = False
        self.wiped = False

        self.root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass
        (self.root / MARKER_NAME).touch()
        self.cache_dir.mkdir(exist_ok=True)
        self.tmp_dir.mkdir(exist_ok=True)

        self.db = Database(self.root / DB_NAME)
        self.db.open()
        self.scans = ScanRepository(self.db)
        self.detections = DetectionRepository(self.db)
        self.measurements = MeasurementRepository(self.db)
        self.logs = LogRepository(self.db)
        self.prefs = PrefRepository(self.db)
        if redirect_temp:
            self._redirect_temp()
        log.info("vault ready at %s", self.root)

    # ------------------------------------------------------------ temp paths --
    def _redirect_temp(self) -> None:
        """Point every temp/cache location at the vault until close()/wipe()."""
        if self._redirected:
            return
        names = list(_TEMP_ENV_VARS)
        if os.name == "posix" and os.uname().sysname != "Darwin":
            names.append("XDG_CACHE_HOME")  # Qt shader/icon caches on Linux
        self._saved_env = {k: os.environ.get(k) for k in names}
        self._saved_tempdir = tempfile.tempdir
        for k in _TEMP_ENV_VARS:
            os.environ[k] = str(self.tmp_dir)
        if "XDG_CACHE_HOME" in self._saved_env:
            os.environ["XDG_CACHE_HOME"] = str(self.cache_dir)
        tempfile.tempdir = str(self.tmp_dir)
        self._redirected = True

    def _restore_temp(self) -> None:
        if not self._redirected:
            return
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        tempfile.tempdir = self._saved_tempdir
        self._redirected = False

    def register_temp_path(self, path: Path | str) -> None:
        """Register an extra file/dir (outside the vault) to destroy on wipe."""
        self._extra_paths.append(Path(path))

    def write_cache(self, name: str, data: bytes) -> Path:
        if self.wiped:
            raise VaultClosedError("vault has been wiped")
        target = self.cache_dir / Path(name).name
        target.write_bytes(data)
        return target

    def close(self) -> None:
        self.db.close()
        self._restore_temp()

    def wipe(self) -> WipeReport:
        """Kill-Switch: irreversibly destroy the database, logs, tmp and caches."""
        with self._wipe_lock:
            self.db.close()
            self._restore_temp()
            report = wipe_vault_dir(self.root, self._passes)
            for extra in self._extra_paths:
                _wipe_tree(extra, self._passes, report)
                try:
                    if extra.is_dir():
                        os.rmdir(extra)
                        report.dirs_removed += 1
                except OSError:
                    pass
            self.wiped = True
            return report
