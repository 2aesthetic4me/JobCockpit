"""Second-stage evidence gate: a reviewed, version-bound engineering-fit decision.

The crawler supplies HTML + linked PDFs with hashes. An AI review agent (or human)
produces a JSON decision citing verbatim requirement text and supporting profile
references. Automatic dispatch is denied if review is missing/stale/unmatched.
"""
from __future__ import annotations
import argparse,json,sys
from datetime import datetime, timezone
from pathlib import Path


def approval_status(evidence:dict,review:dict,now=None)->tuple[bool,str]:
    if evidence.get('status')!='VISIBLE_APPLY_ACTION_NEEDS_FIT_REVIEW':return False,'Live application action not independently verified'
    if evidence.get('pdf_errors'):return False,'Linked PDF could not be read'
    if not evidence.get('visible_apply_actions'):return False,'No visible apply action'
    now=now or datetime.now(timezone.utc)
    try:
        verified=datetime.fromisoformat(evidence['verified_at_utc'].replace('Z','+00:00'))
        if verified.tzinfo is None or not (0<=(now-verified).total_seconds()<=24*3600):return False,'Evidence older than 24h or future-dated'
    except (ValueError,KeyError):return False,'Missing valid verification timestamp'
    if review.get('url')!=evidence.get('url'):return False,'Job URL mismatch'
    if review.get('evidence_sha256')!=evidence.get('evidence_sha256'):return False,'Evidence content changed'
    if review.get('decision')!='approved':return False,'Reviewer did not approve'
    if review.get('end_employer_status')!='verified':return False,'End employer and current mandate not verified'
    mandatory=review.get('mandatory_requirements')
    if not isinstance(mandatory,list) or not mandatory:return False,'No mandatory requirements checked'
    official=evidence.get('visible_text','')+'\n'+ '\n'.join(p.get('text','') for p in evidence.get('pdf_sources',[]))
    for r in mandatory:
        quote=r.get('source_quote','') if isinstance(r,dict) else ''
        if len(quote)<8 or quote not in official:return False,'Unsupported or missing source quote'
        if r.get('result')!='met' or not r.get('profile_evidence'):return False,'Unmet or undocumented mandatory criterion'
    if review.get('uncertainties'):return False,'Unresolved reviewer uncertainties'
    return True,'Reviewed criteria pass, but actual dispatch requires a separate explicit instruction and receipt'


def main()->int:
    p=argparse.ArgumentParser();p.add_argument('--evidence',required=True,type=Path);p.add_argument('--review',required=True,type=Path);args=p.parse_args()
    try:
        result=approval_status(json.loads(args.evidence.read_text()),json.loads(args.review.read_text()))
    except (ValueError,OSError) as e:print('BLOCKED',e);return 2
    print(json.dumps({'approved_for_document_preparation':result[0],'reason':result[1]},ensure_ascii=False))
    return 0 if result[0] else 2
if __name__=='__main__':raise SystemExit(main())
