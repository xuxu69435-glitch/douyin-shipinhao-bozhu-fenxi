"""Offline thesis experiments. Reads only specified report exports and public test manifests."""
import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
from statistics import mean, median


def read(file):
    return json.loads(file.read_text(encoding="utf-8-sig"))


def outputs(path, fieldnames, rows):
    with path.open("x", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def inventory(source, out):
    # Use canonical ID only in memory. The candidate sheet stores references to local test rows.
    works = {}
    for file in sorted(source.glob("*-analysis.json")):
        for index, video in enumerate(read(file)["videos"], 1):
            if video.get("evidence_revalidated"):
                works.setdefault(video["platform_video_id"], (file.name, index, video))
    if not works:
        raise ValueError("未找到已校验的历史作品记录")
    candidates, groups = [], Counter()
    for file, index, v in works.values():
        coverage = v.get("sampling") or {}
        duration = coverage.get("duration_seconds")
        if not duration or duration > 180:
            groups["long" if duration else "no_duration"] += 1
            continue
        groups[v["analysis_basis"]] += 1
        candidates.append(dict(sample=f"S{len(candidates)+1:03}", source_file=file, row=index,
            seconds=round(duration,3), basis=v["analysis_basis"], base_frames=coverage["base_frames"],
            adaptive_frames=coverage["selected_frames"], authorized="", genre="", usable_speech="", split=""))
    if not candidates:
        raise ValueError("没有可用的 180 秒以内视频")
    outputs(out, list(candidates[0]), candidates)
    return dict(unique_works=len(works), groups=dict(groups), candidates=len(candidates))


def audit(files):
    totals = Counter()
    for file in files:
        data = read(file)
        if data.get("schema_version") != "report-m2-v1":
            raise ValueError("请提供博主报告 JSON")
        sets = Counter()
        for topic in data["topic_tendencies"]:
            totals["topics"] += 1
            refs = tuple(sorted((x["video_id"], x["transcript_version"], x["segment_id"]) for x in topic["evidence"]))
            if refs:
                sets[refs] += 1
            else:
                totals["without_evidence"] += 1
        totals["reports"] += 1
        totals["distinct_lists_within_reports"] += len(sets)
        totals["topics_sharing_lists"] += sum(n for n in sets.values() if n>1)
    return {**totals, "semantic_accuracy_measured": False}


def reference_check(z):
    materials = {m["segment_id"]:m for m in z["materials"]}
    if len(materials)!=len(z["materials"]):
        raise ValueError("材料编号重复")
    def walk(node):
        if isinstance(node,list):
            for item in node:
                yield from walk(item)
        if isinstance(node,dict):
            if "segment_id" in node:
                row=materials.get(node["segment_id"])
                yield bool(row and node["video_id"]==z["video_id"] and node["transcript_version"]==z["transcript_version"]
                           and all(row[k]==node[k] for k in ("start_ms","end_ms","source_kind")))
            else:
                for item in node.values():
                    yield from walk(item)
    return list(walk(z["analysis"]))


ARMS = ("speech","speech_caption","speech_frames","all","base_frames")
RATING = ["sample","arm","reviewer","observation","support","completeness","specificity","true_ms","found_ms",
          "locating","seconds","correct"]


def plan(files, out):
    """Freeze the source IDs per ablation arm. No model is contacted."""
    out.mkdir(parents=True, exist_ok=False)
    checks, rows, seen = [], [], set()
    for i, file in enumerate(files, 1):
        z = read(file)
        if z.get("scope")!="single_video" or z["video_id"] in seen:
            raise ValueError("仅接受不重复的单作品报告")
        seen.add(z["video_id"])
        hits = reference_check(z)
        checks.extend(hits)
        if not hits or not all(hits):
            raise ValueError("原始引用无效，停止纳入")
        name = f"V{i:03}"
        parts = z["materials"]
        def choose(arm, m):
            k = m["source_kind"]
            if k=="asr":
                return True
            if k=="caption":
                return arm in ("speech_caption","all","base_frames")
            if k=="frame":
                return arm in ("speech_frames","all") or (arm=="base_frames" and
                    any(s in m["text"] for s in ("每秒基础帧","末尾覆盖")))
            return False
        selected = {}
        for arm in ARMS:
            group = [m for m in parts if choose(arm,m)]
            sources = {m["source_kind"] for m in group}
            required = {"speech":{"asr"}, "speech_caption":{"asr","caption"}, "speech_frames":{"asr","frame"},
                        "all":{"asr","caption","frame"}, "base_frames":{"asr","caption","frame"}}[arm]
            if sources == required:
                selected[arm]=[m["segment_id"] for m in group]
                rows.append(dict(sample=name,arm=arm))
        frozen = dict(sample=name, transcript_version=z["transcript_version"], source_version=z["analysis_version"],
                      available_groups=selected, complete=len(selected)==len(ARMS))
        (out/(name+".json")).write_text(json.dumps(frozen,ensure_ascii=False,indent=2),encoding="utf8")
    outputs(out/"ratings.csv", RATING, rows)
    return dict(videos=len(seen), valid_references=sum(checks), total_references=len(checks),
                available_arms=len(rows), models_called=False)


def ratio(n,d):
    return round(n/d,4) if d else None


EVENT_FIELDS = ["sample", "event", "start_ms", "end_ms", "description", *ARMS]
TRANSCRIPT_FIELDS = ["sample", "reference", "hypothesis"]


def event_coverage(rows):
    """Count each reference event once. Exclude partially rated works from that arm."""
    seen, totals = set(), Counter()
    hits = defaultdict(Counter)
    for row in rows:
        key = (row["sample"].strip(), row["event"].strip())
        if not all(key) or key in seen or not row["description"].strip():
            raise ValueError("人工事件的样本、编号和内容必须完整且编号不能重复")
        seen.add(key)
        if not 0 <= int(row["start_ms"]) <= int(row["end_ms"]):
            raise ValueError("人工事件时间无效")
        totals[key[0]] += 1
        for arm in ARMS:
            mark = row[arm]
            if mark not in ("", "0", "1"):
                raise ValueError("事件匹配只能填 0、1 或留空")
            if mark:
                hits[arm][key[0], "evaluated"] += 1
                hits[arm][key[0], "matched"] += int(mark)
    groups = []
    for arm in ARMS:
        complete = [s for s in totals if hits[arm][s, "evaluated"] == totals[s]]
        n = sum(totals[s] for s in complete)
        m = sum(hits[arm][s, "matched"] for s in complete)
        groups.append(dict(arm=arm, complete_samples=complete, incomplete=len(totals)-len(complete),
                           events=n, matched=m, coverage=ratio(m,n)))
    return {"registered_events": len(seen), "groups": groups}


def transcript_error(rows):
    """Micro-averaged character error rate on paired human and ASR text."""
    import unicodedata

    def normalize(value):
        text = unicodedata.normalize("NFKC", value).casefold()
        return "".join(c for c in text if not c.isspace() and not unicodedata.category(c).startswith("P"))

    def edits(a, b):
        prev = list(range(len(b)+1))
        for i, ca in enumerate(a, 1):
            current = [i]
            for j, cb in enumerate(b, 1):
                current.append(min(prev[j]+1, current[-1]+1, prev[j-1]+int(ca!=cb)))
            prev = current
        return prev[-1]

    counts = {}
    for row in rows:
        sample = row["sample"].strip()
        ref, hyp = normalize(row["reference"]), normalize(row["hypothesis"])
        if not sample or not ref or sample in counts:
            raise ValueError("样本编号重复或缺少编号、参考转写")
        counts[sample] = (len(ref), edits(ref, hyp))
    n = sum(c[0] for c in counts.values())
    errors = sum(c[1] for c in counts.values())
    return {"samples": len(counts), "reference_chars": n, "edits": errors, "cer": ratio(errors,n)}


def ratings(rows):
    import math
    groups, votes = defaultdict(list), defaultdict(dict)
    seen = set()
    for r in rows:
        if not all(isinstance(r.get(key), str) for key in RATING) or None in r:
            raise ValueError("评分表列缺失或数目不匹配")
        if not any(r[key].strip() for key in RATING[2:]):
            continue
        if not all(r[k].strip() for k in ("sample","arm","reviewer","observation")):
            raise ValueError("缺少样本、组别、评价者或观察编号")
        k=(r["sample"],r["arm"],r["observation"],r["locating"])
        if (k,r["reviewer"]) in seen:
            raise ValueError("重复评分")
        seen.add((k,r["reviewer"]))
        if r["support"] not in ("supported","partial","unsupported","unrated"):
            raise ValueError("请使用规定的支持度标签")
        if r["locating"] not in ("","on","off") or r["correct"] not in ("","0","1"):
            raise ValueError("非法条件或正确性取值")
        for key in ("true_ms","found_ms","seconds","completeness","specificity"):
            if r[key]:
                num=float(r[key])
                if not math.isfinite(num) or num<0 or (key in ("completeness","specificity") and num not in (1,2,3,4,5)):
                    raise ValueError("分数、时间或定位值超出范围")
        if bool(r["true_ms"]) != bool(r["found_ms"]):
            raise ValueError("定位误差需要同时填写参考和实际时点")
        if r["support"]!="unrated":
            votes[k][r["reviewer"]]=r["support"]
        groups[(r["arm"],r["locating"])].append(r)
    result=[]
    for (arm,loc), group in sorted(groups.items()):
        marks=Counter(x["support"] for x in group)
        n=len(group)-marks["unrated"]
        errors=[abs(float(x["true_ms"])-float(x["found_ms"])) for x in group if x["true_ms"] and x["found_ms"]]
        stats=dict(arm=arm,locating=loc,samples=len({x["sample"] for x in group}),rows=len(group),rated=n,
                   labels=dict(marks),fully_supported=ratio(marks["supported"],n),
                   error_n=len(errors),median_error_ms=median(errors) if errors else None,within_1s=ratio(sum(v<=1000 for v in errors),len(errors)))
        for field in ("completeness","specificity","seconds","correct"):
            values=[float(x[field]) for x in group if x[field]]
            stats[field+"_n"]=len(values)
            stats[field]=round((median if field=="seconds" else mean)(values),4) if values else None
        result.append(stats)
    pairs=defaultdict(list)
    for choice in votes.values():
        if len(choice)==2:
            a,b=sorted(choice)
            pairs[a,b].append((choice[a],choice[b]))
    agreement=[]
    for reviewers, labels in pairs.items():
        n=len(labels)
        a,b=map(Counter,zip(*labels))
        observed=sum(x==y for x,y in labels)/n
        expected=sum(a[x]*b[x] for x in a)/(n*n)
        agreement.append(dict(reviewers=reviewers,paired=n,observed=round(observed,4),
                              kappa=ratio(observed-expected,1-expected)))
    return {"groups":result,"two_rater_agreement":agreement}


def annotations(files):
    result=Counter()
    seen=set()
    for file in files:
        doc=read(file)
        if doc["schema"]!="verification-v1":
            raise ValueError("需要人工核验导出文件")
        key=doc["video_id"],doc["analysis_version"]
        if key in seen:
            raise ValueError("同一版本请仅提供最新导出")
        seen.add(key)
        for obs in doc["observations"]:
            result[(obs["latest"] or {}).get("verdict","unrated")]+=1
    n=sum(result[x] for x in ("supported","partial","unsupported"))
    return {"latest":dict(result),"rated":n,"fully_supported":ratio(result["supported"],n)}


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    sub=ap.add_subparsers(dest="mode",required=True)
    for cmd in ("inventory","audit","plan","ratings","annotations","events","transcripts"):
        parser=sub.add_parser(cmd)
        parser.add_argument("paths",type=Path,nargs="+" if cmd in ("audit","plan","annotations","ratings") else 1)
        if cmd in ("inventory","plan"):
            parser.add_argument("--out",type=Path,required=True)
    a=ap.parse_args()
    if a.mode in ("ratings", "events", "transcripts"):
        fields, analyze = {"ratings": (RATING, ratings), "events": (EVENT_FIELDS, event_coverage),
                           "transcripts": (TRANSCRIPT_FIELDS, transcript_error)}[a.mode]
        def rows():
            for path in a.paths:
                with path.open(encoding="utf-8-sig", newline="") as stream:
                    reader = csv.DictReader(stream)
                    if reader.fieldnames != fields:
                        raise ValueError("表头不匹配，请用对应模式的原始模板")
                    for row in reader:
                        if None in row or None in row.values():
                            raise ValueError("列数不匹配")
                        yield row
        result = analyze(rows())
    elif a.mode=="inventory":
        result=inventory(a.paths[0],a.out)
    elif a.mode=="plan":
        result=plan(a.paths,a.out)
    else:
        result=(audit if a.mode=="audit" else annotations)(a.paths)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
