"""One-way import of the explicitly supported ACE Studio tables and session files."""

import argparse
import json
import pickle
import pickletools
import sqlite3
from collections import OrderedDict
from contextlib import closing
from io import BytesIO
from pathlib import Path
from typing import Any, ClassVar

from .db import TABLES, QuantDB

_DEFAULT_SOURCE = Path("data/legacy_studio.db")


class _Container(dict):
    """Inert stand-in for pickled instance dictionaries. Never run third-party code."""


class _SessionReader(pickle.Unpickler):
    _containers: ClassVar[set[tuple[str, str]]] = {
        ("requests.sessions", "Session"),
        ("requests.cookies", "RequestsCookieJar"),
        ("http.cookiejar", "Cookie"),
        ("http.cookiejar", "DefaultCookiePolicy"),
        ("requests.structures", "CaseInsensitiveDict"),
        ("requests.adapters", "HTTPAdapter"),
        ("urllib3.util.retry", "Retry"),
        ("requests.auth", "HTTPBasicAuth"),
    }
    _safe: ClassVar[dict[tuple[str, str], type]] = {
        ("builtins", t.__name__): t for t in (dict, list, set, frozenset, tuple)
    }
    _safe["collections", "OrderedDict"] = OrderedDict

    def find_class(self, module: str, name: str) -> type:
        key = module, name
        if key in self._containers:
            return _Container
        if key in self._safe:
            return self._safe[key]
        raise pickle.UnpicklingError("Unsupported session class")


def _cookies(path: Path) -> list[dict[str, Any]]:
    raw = path.read_bytes()
    for op, _, _ in pickletools.genops(raw):
        if op.name in {"EXT1", "EXT2", "EXT4", "PERSID", "BINPERSID"}:
            raise pickle.UnpicklingError("Unsupported session opcode")
    session = _SessionReader(BytesIO(raw)).load()
    jar = getattr(session, "cookies", session)
    tree = getattr(jar, "_cookies", {})
    keys = ("name", "value", "domain", "path", "expires", "secure")
    return [
        {key: getattr(cookie, key, None) for key in keys}
        for paths in tree.values()
        for entries in paths.values()
        for cookie in entries.values()
        if isinstance(cookie, _Container) and cookie.name
    ]


def _copy_table(src: sqlite3.Connection, dst: sqlite3.Connection, name: str) -> int:
    source = {row[1] for row in src.execute(f'PRAGMA table_info("{name}")')}
    columns = [row[1] for row in dst.execute(f'PRAGMA table_info("{name}")') if row[1] in source]
    if not columns:
        return 0
    names = ",".join(f'"{c}"' for c in columns)
    query = f'SELECT {names} FROM "{name}"'
    if name == "operator_ref" and "scope" in source:
        # The legacy key included scope. Prefer REGULAR when collapsing duplicate names.
        query += " ORDER BY scope='REGULAR'"
    cursor = src.execute(query)
    sql = f'INSERT OR REPLACE INTO "{name}" ({names}) VALUES ({",".join("?" for _ in columns)})'
    count = 0
    while batch := cursor.fetchmany(5000):
        with dst:
            dst.executemany(sql, batch)
        count += len(batch)
    return count


def migrate_from_legacy(
    source_db: Path,
    target_db: Path,
    *,
    legacy_session_pkl: Path | None = None,
    secrets_dir: Path | None = None,
    data_dir: Path | None = None,
    legacy_options_json: Path | None = None,
) -> dict[str, Any]:
    from .brain import _write_json

    source, target = Path(source_db).resolve(strict=True), Path(target_db).resolve()
    data = Path(data_dir or target.parent).resolve()
    secrets = Path(secrets_dir or data.parent / "secrets").resolve()
    protected = (Path.home() / "secrets").resolve()
    if target.exists() and target.samefile(source):
        raise ValueError("Source and destination databases must differ")
    if any(p.is_relative_to(protected) for p in (target, data, secrets)):
        raise ValueError("Refusing to write to legacy secrets")
    uri = source.as_uri() + "?mode=ro"
    if not Path(str(source) + "-wal").exists():
        uri += "&immutable=1"  # Avoid creating WAL sidecars for a quiescent source.
    db = QuantDB(target)
    with closing(sqlite3.connect(uri, uri=True)) as src, db.connect() as dst:
        src.execute("PRAGMA trusted_schema=OFF")
        src.execute("BEGIN")
        present = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # mr_runs and mr_strategy_configs reference one another across batch boundaries.
        # Disable enforcement only on this private import connection, then verify all links.
        dst.execute("PRAGMA foreign_keys=OFF")
        counts = {t: _copy_table(src, dst, t) for t in TABLES if t in present}
        dst.execute("PRAGMA foreign_keys=ON")
        if dst.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.IntegrityError("Incomplete foreign keys in imported tables")
        dst.execute("VACUUM")
        check = dst.execute("PRAGMA quick_check").fetchone()[0]

    migrated = copied = False
    if legacy_session_pkl:
        pkl = Path(legacy_session_pkl)
        session = secrets / "brain_session.json"
        if (
            pkl.is_file()
            and (not session.exists() or session.stat().st_mtime < pkl.stat().st_mtime)
            and (cookies := _cookies(pkl))
        ):
            _write_json(session, {"cookies": cookies})
            migrated = True
        for name in ("brain-profile.json", "session-status.json"):
            src_file = pkl.with_name(name)
            if src_file.is_file() and not (secrets / name).exists():
                _write_json(secrets / name, json.loads(src_file.read_text(encoding="utf-8-sig")))
    options = (
        Path(legacy_options_json) if legacy_options_json else source.with_name("wqb_options.json")
    )
    if options.is_file() and not (data / "wqb_options.json").exists():
        _write_json(data / "wqb_options.json", json.loads(options.read_text(encoding="utf-8-sig")))
        copied = True
    return {
        "tables": counts,
        "source_bytes": source.stat().st_size,
        "target_bytes": target.stat().st_size,
        "quick_check": check,
        "session_migrated": migrated,
        "options_copied": copied,
    }


def main() -> None:
    from ace_lab.config import Settings

    home = Settings.from_env().home
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-db", type=Path, default=_DEFAULT_SOURCE)
    parser.add_argument("--target-db", type=Path, default=home / "data" / "quant.db")
    parser.add_argument(
        "--legacy-session-pkl", type=Path, default=Path.home() / "secrets/session.pkl"
    )
    parser.add_argument("--legacy-options-json", type=Path)
    parser.add_argument("--secrets-dir", type=Path, default=home / "secrets")
    parser.add_argument("--data-dir", type=Path, default=home / "data")
    print(json.dumps(migrate_from_legacy(**vars(parser.parse_args())), indent=2))


if __name__ == "__main__":
    main()
