"""Consistent, integrity-checked SQLite backup for Appam single-node deployments.

Usage:
  python backend/scripts/backup_sqlite.py --source /data/projects.sqlite3 --destination /backups/projects
The backup is written to a temporary file and atomically renamed only after integrity_check.
"""
from __future__ import annotations
import argparse
import os
import sqlite3
import time
from pathlib import Path

def backup(source: Path, destination_dir: Path) -> Path:
    if not source.is_file():
        raise FileNotFoundError(source)
    destination_dir.mkdir(parents=True, exist_ok=True)
    stamp=time.strftime("%Y%m%dT%H%M%SZ",time.gmtime())
    final=destination_dir/f"{source.stem}-{stamp}.sqlite3"
    temporary=destination_dir/(final.name+".partial")
    src=sqlite3.connect(f"file:{source}?mode=ro",uri=True,timeout=30)
    dst=sqlite3.connect(str(temporary),timeout=30)
    try:
        src.execute("PRAGMA busy_timeout=30000")
        src.backup(dst,pages=256,sleep=0.05)
        check=dst.execute("PRAGMA integrity_check").fetchone()[0]
        if check!="ok":
            raise RuntimeError(f"Backup integrity check failed: {check}")
        dst.execute("PRAGMA journal_mode=DELETE")
        dst.commit()
    except Exception:
        dst.close(); src.close()
        temporary.unlink(missing_ok=True)
        raise
    dst.close(); src.close()
    with temporary.open("rb") as handle:
        os.fsync(handle.fileno())
    os.replace(temporary,final)
    return final

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--source",required=True,type=Path)
    parser.add_argument("--destination",required=True,type=Path)
    args=parser.parse_args()
    print(backup(args.source,args.destination))

if __name__=="__main__":
    main()
