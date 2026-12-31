"""Recover only measured normalized scores from the official single-task checkpoint."""
import json
import math
from pathlib import Path
import sys


def read(path):
    try:
        if path.stat().st_size <= 16*1024*1024:
            result=json.loads(path.read_bytes())
            if isinstance(result,dict): return result
    except (OSError,ValueError,RecursionError):
        pass
    return {}


def valid(x):
    return type(x) in (int,float) and 0 <= x <= 1 and math.isfinite(x)


def outcome(root,task,rc):
    manifest=read(root/"artifacts"/"manifest.json").get("tasks",{})
    item=manifest.get(task) if isinstance(manifest,dict) else None
    score=item.get("reward") if isinstance(item,dict) else None
    results=read(root/"results.json")
    rows=results.get("tasks")
    row=rows[0] if isinstance(rows,list) and len(rows)==1 else None
    if not isinstance(row,dict) or row.get("id")!=task: row={}
    reason={"grader failed":"grader","checks failed":"checks","no reward":"no_reward",
            "evaluator":"evaluator","harness":"harness","no trial":"no_trial","image":"image",
            "harbor failed":"harbor","artifact":"artifact"}.get(row.get("kind") if isinstance(row.get("kind"),str) else "", "unknown")
    if rc in (124,137): reason="deadline_or_kill"
    measured=(row.get("measured") is True and results.get("complete") is True and
              results.get("unmeasured")==[] and valid(row.get("score")))
    if valid(score):
        if row and (not measured or score!=row["score"]):
            return "none","none","conflict"
        return str(score),"manifest","ok" if rc==0 else reason
    if measured and score is None:
        return str(row["score"]),"checkpoint","manifest_missing"
    return "none","none",reason


if __name__=="__main__":
    print(*outcome(Path(sys.argv[1]),sys.argv[2],int(sys.argv[3])))
