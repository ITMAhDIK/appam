import importlib.util
import sqlite3
import sys
from pathlib import Path

SCRIPT=Path(__file__).resolve().parents[2]/"scripts"/"backup_sqlite.py"
spec=importlib.util.spec_from_file_location("appam_sqlite_backup",SCRIPT)
module=importlib.util.module_from_spec(spec)
sys.modules[spec.name]=module
spec.loader.exec_module(module)

def test_backup_is_atomic_and_integrity_checked(tmp_path):
    source=tmp_path/"live.sqlite3"
    conn=sqlite3.connect(source)
    conn.execute("CREATE TABLE sample(id INTEGER PRIMARY KEY,value TEXT)")
    conn.execute("INSERT INTO sample(value) VALUES('durable')")
    conn.commit(); conn.close()
    result=module.backup(source,tmp_path/"backups")
    assert result.exists()
    check=sqlite3.connect(result)
    assert check.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
    assert check.execute("SELECT value FROM sample").fetchone()[0]=="durable"
    check.close()
    assert not list((tmp_path/"backups").glob("*.partial"))
