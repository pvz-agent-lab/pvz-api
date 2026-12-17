"""Read-only, hash-checked field projections of native recordings."""
import gzip
import hashlib
import json


def project(folder, receipt, target):
    # A trace name is server-generated and resolved only from the journal.
    checksum=hashlib.sha256()
    changes=[]
    previous=None
    count=0
    with gzip.open(folder/receipt['trace'],'rb') as stream:
        for raw in stream:
            checksum.update(raw)
            frame=json.loads(raw)
            count+=1
            z=next((z for z in frame['zombies'] if z[0]==target),None) if target else None
            subject=[z[1],z[2],z[6],z[9]] if z else None
            plants=[[p[0],p[4]] for p in frame['plants'] if p[3] in (30,37,41,42) and not p[9]]
            # Keep the first frame of every interval, including an empty tile.
            key=(subject,plants,frame['wave'])
            if key!=previous:
                changes.append([frame['tick'],*key])
                previous=key
    if count!=receipt['frames'] or checksum.hexdigest()!=receipt['trace_sha256']:
        raise ValueError('missing or corrupted trace')
    return dict(target=target, changes=changes, frames=count, trace_sha256=checksum.hexdigest())
