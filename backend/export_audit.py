"""Verify and export the public audit chain. Never exports signed bytes or secrets."""
import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

def export(db_path,output):
    db=sqlite3.connect('file:'+str(Path(db_path).resolve())+'?mode=ro',uri=True)
    previous='0'*64
    lines=[]
    for seq,payload,prior,digest in db.execute('SELECT seq,payload,previous_hash,hash FROM audit ORDER BY seq'):
        if prior!=previous or hashlib.sha256((previous+payload).encode()).hexdigest()!=digest:
            raise ValueError('AUDIT_CHAIN_INVALID')
        lines.append(json.dumps(dict(seq=seq,event=json.loads(payload),previous_hash=prior,hash=digest),sort_keys=True))
        previous=digest
    db.close()
    path=Path(output)
    path.write_text('\n'.join(lines)+'\n')
    checksum=hashlib.sha256(path.read_bytes()).hexdigest()
    Path(str(path)+'.sha256').write_text(checksum+'\n')
    return {'events':len(lines),'head':previous,'sha256':checksum}

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('database'); parser.add_argument('output')
    args=parser.parse_args()
    print(json.dumps(export(args.database,args.output)))
