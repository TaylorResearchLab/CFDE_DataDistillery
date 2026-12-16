#!/usr/bin/env python3
"""Compare GENCODE reference-chromosome GTFs, preserving versioned identifiers."""
import argparse
import csv
import gzip
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ATTR = re.compile(r'(\S+)\s+"([^"]*)";')
VERSION = re.compile(r'^((?:ENSG|ENST|ENSE)[0-9]+)(?:\.([0-9]+))?(_PAR_Y)?$')
CHROMS = {"chr"+str(i) for i in range(1,23)} | {"chrX","chrY","chrM"}

def stable(identifier):
    m = VERSION.fullmatch(identifier)
    if not m:
        raise ValueError(f"Unexpected identifier: {identifier}")
    return m[1]+(m[3] or "")

def sha256(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda:f.read(8*1024*1024),b""):
            h.update(block)
    return h.hexdigest()

def parse(path):
    genes, tx = {}, {}
    exons, cds = defaultdict(list), defaultdict(list)
    headers, counts = [], Counter()
    with gzip.open(path,"rt") as f:
        for lineno,line in enumerate(f,1):
            if line.startswith("#"):
                headers.append(line.rstrip())
                continue
            chrom,source,feature,start,end,score,strand,frame,raw = line.rstrip("\n").split("\t")
            if chrom not in CHROMS:
                counts["excluded_noncanonical_rows"]+=1
                continue
            if feature not in {"gene","transcript","exon","CDS"}:
                continue
            a=dict(ATTR.findall(raw))
            start,end=int(start),int(end)
            if start<1 or end<start:
                raise ValueError(f"Invalid interval at {path}:{lineno}")
            gid=stable(a["gene_id"])
            counts[feature]+=1
            if feature in {"gene","transcript"}:
                ident=a["gene_id" if feature=="gene" else "transcript_id"]
                k=stable(ident)
                record=dict(id=ident,gene_id=gid,chromosome=chrom,start=start,end=end,strand=strand,
                            name=a.get("gene_name" if feature=="gene" else "transcript_name",""),
                            biotype=a.get("gene_type" if feature=="gene" else "transcript_type",""),
                            hgnc_id=a.get("hgnc_id",""))
                dest=genes if feature=="gene" else tx
                if k in dest:
                    raise ValueError(f"Duplicate stable ID {k} at {path}:{lineno}")
                dest[k]=record
            else:
                tid=stable(a["transcript_id"])
                if feature=="exon":
                    exons[tid].append((chrom,start,end,strand,a.get("exon_id","")))
                else:
                    cds[tid].append((chrom,start,end,strand,frame))
    if not genes or not tx:
        raise ValueError(f"No gene/transcript records in {path}")
    if set(exons)-set(tx) or set(cds)-set(tx):
        raise ValueError("Feature refers to absent transcript")
    for tid,t in tx.items():
        if t["gene_id"] not in genes:
            raise ValueError(f"Missing parent gene for {tid}")
        if tid not in exons:
            raise ValueError(f"Missing exons for {tid}")
        e=sorted(exons[tid])
        t["exon_count"]=len(e)
        t["exon_structure"]=tuple(x[:4] for x in e)
        t["exon_identifiers"]=tuple(x[4] for x in e)
        t["cds_structure"]=tuple(sorted(cds.get(tid,[])))
    return genes,tx,headers,dict(counts)

def write_tsv(path,fields,rows):
    with path.open("w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=fields,delimiter="\t",lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k:json.dumps(v,separators=(",",":")) if isinstance(v,(tuple,list,dict)) else v for k,v in r.items()})

def compare(kind,old,new,out):
    fields=list(next(iter(old.values())))
    added=sorted(new.keys()-old.keys())
    removed=sorted(old.keys()-new.keys())
    common=sorted(old.keys()&new.keys())
    write_tsv(out/f"{kind}_added.tsv",["stable_id"]+fields,
              (dict(stable_id=k,**new[k]) for k in added))
    write_tsv(out/f"{kind}_removed.tsv",["stable_id"]+fields,
              (dict(stable_id=k,**old[k]) for k in removed))
    categories={"version":["id"],"coordinates":["chromosome","start","end","strand"],
                "biotype":["biotype"],"name":["name"],"hgnc":["hgnc_id"]}
    if kind=="transcript":
        categories.update(parent_gene=["gene_id"],exon_structure=["exon_structure"],
                          exon_identifiers=["exon_identifiers"],cds_structure=["cds_structure"])
    counts={}
    all_changed=set()
    for category,cols in categories.items():
        changed=[k for k in common if any(old[k][c]!=new[k][c] for c in cols)]
        all_changed.update(changed)
        counts[category]=len(changed)
        write_tsv(out/f"{kind}_{category}_changes.tsv",
                  ["stable_id","old_id","new_id"]+[p+c for c in cols if c!="id" for p in ("old_","new_")],
                  (dict(stable_id=k,old_id=old[k]["id"],new_id=new[k]["id"],
                        **{p+c:d[k][c] for c in cols if c!="id" for p,d in (("old_",old),("new_",new))})
                   for k in changed))
    write_tsv(out/f"{kind}_identity_map.tsv",["stable_id","old_id","new_id","status"],
              (dict(stable_id=k,old_id=old.get(k,{}).get("id",""),new_id=new.get(k,{}).get("id",""),
                    status="added" if k not in old else "absent_in_47" if k not in new else "shared_changed" if k in all_changed else "shared_unchanged")
               for k in sorted(old.keys()|new.keys())))
    return dict(v41=len(old),v47=len(new),added=len(added),absent_in_47=len(removed),
                shared=len(common),shared_changed=len(all_changed),shared_unchanged=len(common)-len(all_changed),
                changes=counts,biotypes_v41=dict(Counter(r["biotype"] for r in old.values())),
                biotypes_v47=dict(Counter(r["biotype"] for r in new.values())))

def self_test():
    assert stable("ENSG000001.2_PAR_Y")=="ENSG000001_PAR_Y"
    assert stable("ENST000001.17")=="ENST000001"
    assert stable("ENSG000001.2")!=stable("ENSG000001.2_PAR_Y")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--v41",type=Path,required=True)
    p.add_argument("--v47",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    self_test()
    a.out.mkdir(parents=True,exist_ok=False)
    g41,t41,h41,c41=parse(a.v41)
    g47,t47,h47,c47=parse(a.v47)
    report={"scope":"canonical chromosomes chr1-22, chrX, chrY, chrM; one-based inclusive GTF coordinates",
            "inputs":{"v41":{"file":a.v41.name,"sha256":sha256(a.v41),"headers":h41,"features":c41},
                      "v47":{"file":a.v47.name,"sha256":sha256(a.v47),"headers":h47,"features":c47}},
            "gene":compare("gene",g41,g47,a.out),"transcript":compare("transcript",t41,t47,a.out),
            "limitations":["Absence is not proof of retirement or replacement.",
                           "Change categories overlap.",
                           "Exon structure compares genomic exon intervals, independently of exon identifiers.",
                           "This is an upstream annotation diff, not an installed DDKG dependency audit."]}
    (a.out/"summary.json").write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps({k:report[k] for k in ("scope","gene","transcript")},indent=2))

if __name__=="__main__":
    main()
