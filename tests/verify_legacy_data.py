"""Compare V1 records with an upgraded installation without exposing contents."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

TABLES={
    "entries":"SELECT id,kind,title,body,draft,updated FROM entries ORDER BY id",
    "notes":"SELECT source_id,note,bookmarked FROM notes ORDER BY source_id",
    "settings":"SELECT key,value FROM settings ORDER BY key",
}

def fingerprint(installation):
    folder=installation/"data"
    database=folder/"xv.sqlite3"
    output={}
    with closing(sqlite3.connect(database.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        for name,query in TABLES.items():
            rows=db.execute(query).fetchall()
            output[name]={"count":len(rows),
                          "sha256":sha256(json.dumps(rows,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()}
        output["v2_table_present"]=bool(db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='compile_runs'").fetchone())
    key_file=folder/".secrets.bin"
    output["encrypted_blob_sha256"]=sha256(key_file.read_bytes()).hexdigest() if key_file.is_file() else None
    return output

def main():
    cli=argparse.ArgumentParser()
    cli.add_argument("previous",type=Path)
    cli.add_argument("current",type=Path)
    cli.add_argument("proof",type=Path)
    args=cli.parse_args()
    old=fingerprint(args.previous)
    new=fingerprint(args.current)
    matches=all(old[key]==new[key] for key in (*TABLES,"encrypted_blob_sha256"))
    proof={"legacy_rows_and_encrypted_file_match":matches,"previous":old,"current":new}
    args.proof.write_text(json.dumps(proof,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("Legacy data identical:",matches,"V2 table created:",new["v2_table_present"])
    assert matches and new["v2_table_present"]

if __name__=="__main__":
    main()
