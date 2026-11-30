"""Export ranked UNVERIFIED candidates for ChatGPT or human engineering-fit review.

No SMTP, no portal action, no canonical SQLite modification. Exports the current
persistent queue without changing state. A positive recommendation must still be
verified against the current employer vacancy and mandatory requirements.
"""
from __future__ import annotations
import argparse,json,sqlite3
from pathlib import Path
from datetime import datetime,timezone


def export(queue:Path,output:Path,limit:int=12,include_possible:bool=True):
    if not queue.exists():raise FileNotFoundError(queue)
    c=sqlite3.connect(queue.resolve().as_uri()+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
    where="stage in ('sql_checked','needs_review'"+(",'possible_duplicate'" if include_possible else '')+")"
    rows=[dict(r) for r in c.execute(f'''select candidate_key,company,title,location,url,source,description,
      assigned_track,stage,match_reason,triage_score,review_notes,manual_decision from candidates where {where}
      order by case stage when 'needs_review' then 0 when 'sql_checked' then 1 else 2 end,
      triage_score desc,last_seen desc limit ?''',(limit,))]
    c.close()
    output.parent.mkdir(parents=True,exist_ok=True)
    out={'exported_at':datetime.now(timezone.utc).isoformat(),'review_count':len(rows),
      'policy':{'good_fit_requires':'current original employer/ATS advert plus all hard requirements evidenced',
         'no_auto_submit':True,'no_auto_email':True,'sql_truth':'own profile SQLite; queue is only staging'},'candidates':rows}
    output.write_text(json.dumps(out,indent=2,ensure_ascii=False),encoding='utf-8')
    return out

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--queue',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--limit',type=int,default=12)
    args=p.parse_args();out=export(args.queue,args.output,max(1,min(args.limit,100)))
    print(json.dumps({'exported':out['review_count'],'file':str(args.output)}))
