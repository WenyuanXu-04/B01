"""Download pinned official ModelScope files and verify every SHA-256."""
from __future__ import annotations
import argparse
import concurrent.futures
import hashlib
import json
from pathlib import Path
import time
import urllib.parse
import urllib.request


def digest(path):
    h=hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4*1024*1024), b""):h.update(chunk)
    return h.hexdigest()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest",type=Path,default=Path(__file__).resolve().parents[1]/"configs/embedding_model_manifest.json")
    p.add_argument("--output",type=Path,required=True)
    args=p.parse_args()
    spec=json.loads(args.manifest.read_text(encoding="utf-8"))
    if spec["model_id"]!="Qwen/Qwen3-VL-Embedding-2B":raise ValueError("unexpected model")
    root=args.output.resolve()
    root.mkdir(parents=True,exist_ok=True)
    started=time.perf_counter()
    def fetch(item):
        path=(root/item["Path"]).resolve()
        if root not in path.parents:raise ValueError("invalid output path")
        path.parent.mkdir(parents=True,exist_ok=True)
        if path.exists():
            if path.stat().st_size==item["Size"] and digest(path)==item["Sha256"]:
                return item["Path"],"verified_existing"
            raise ValueError("existing model file differs: "+item["Path"])
        url="https://modelscope.cn/models/"+spec["model_id"]+"/resolve/"+item["Revision"]+"/"+urllib.parse.quote(item["Path"])
        partial=path.with_name(path.name+".part")
        if item["Size"] > 512 * 1024 * 1024:
            # Preserve a sequential prefix, then verify the complete file hash.
            prefix = partial.stat().st_size if partial.exists() else 0
            if prefix > item["Size"]:raise ValueError("oversized partial file")
            ranges = [(start,min(start+32*1024*1024,item["Size"])-1)
                      for start in range(prefix,item["Size"],32*1024*1024)]
            def segment(bounds):
                start,end=bounds
                chunk_path=partial.with_name(partial.name+f".seg-{start:012d}")
                size=end-start+1
                if chunk_path.exists() and chunk_path.stat().st_size==size:return chunk_path
                request=urllib.request.Request(url,headers={"Range":f"bytes={start}-{end}"})
                with urllib.request.urlopen(request,timeout=60) as response:
                    expected=f"bytes {start}-{end}/{item['Size']}"
                    if response.status!=206 or response.headers.get("Content-Range")!=expected:
                        raise ValueError("server did not honor requested range")
                    with chunk_path.open("wb") as out:
                        remaining=size
                        while remaining:
                            data=response.read(min(1024*1024,remaining))
                            if not data:raise EOFError("short range download")
                            out.write(data);remaining-=len(data)
                print("range",start,end,"complete",flush=True)
                return chunk_path
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as workers:
                chunks=list(workers.map(segment,ranges))
            with partial.open("ab") as out:
                for piece in chunks:
                    with piece.open("rb") as stream:
                        for data in iter(lambda:stream.read(4*1024*1024),b""):out.write(data)
            count=partial.stat().st_size
            h_value=digest(partial)
        else:
            if partial.exists():raise FileExistsError(partial)
            h=hashlib.sha256()
            count=0
            with urllib.request.urlopen(url,timeout=60) as response, partial.open("xb") as out:
                while True:
                    chunk=response.read(4*1024*1024)
                    if not chunk:break
                    out.write(chunk);h.update(chunk);count+=len(chunk)
            h_value=h.hexdigest()
        if count!=item["Size"] or h_value!=item["Sha256"]:
            raise ValueError("download checksum mismatch: "+item["Path"])
        partial.rename(path)
        print(item["Path"],count,"verified",flush=True)
        return item["Path"],"downloaded_verified"
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(fetch,spec["files"]))
    report={"model_id":spec["model_id"],"hf_revision":spec["hf_revision"],
            "files":spec["files"],"results":results,"seconds":time.perf_counter()-started}
    (root/"download_report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print("COMPLETE",report["seconds"],flush=True)


if __name__=="__main__":main()
