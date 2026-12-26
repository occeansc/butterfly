#!/usr/bin/env python3
"""Publish native BTH Leadership data and views from validated period reports."""
from __future__ import annotations
import html, json, os, re, shutil
from pathlib import Path
from typing import Any

BASE=Path(__file__).resolve().parent
REPORTS=Path(os.environ.get('BUTTERFLY_REPORTS_DIR') or BASE/'reports')
OUTPUT=Path(os.environ.get('BUTTERFLY_LEADERSHIP_OUTPUT') or BASE.parent/'leadership')

def text(value:str)->str:
    return html.unescape(re.sub(r'\s+',' ',re.sub(r'<[^>]+>',' ',value))).strip()
def metric(source:str,label:str,note:bool=False)->str:
    pattern=rf"<div class='metric'><div class='label'>{re.escape(label)}</div><div class='value'>.*?</div>" + (r"<div class='note'>(.*?)</div>" if note else r"")
    if not note: pattern=rf"<div class='metric'><div class='label'>{re.escape(label)}</div><div class='value'>(.*?)</div>"
    match=re.search(pattern,source,re.S)
    return text(match.group(1)) if match else '—'
def rows(source:str)->list[dict[str,str]]:
    body=re.search(r'<table>.*?<tbody>(.*?)</tbody>',source,re.S)
    if not body:return []
    result=[]
    for raw in re.findall(r'<tr>(.*?)</tr>',body.group(1),re.S):
        cells=re.findall(r'<td[^>]*>(.*?)</td>',raw,re.S)
        if len(cells)!=7:continue
        symbol=re.search(r'<strong>\$(.*?)</strong>',cells[1],re.S)
        name=re.search(r"<span class='company'>(.*?)</span>",cells[1],re.S)
        result.append({'rank':text(cells[0]),'symbol':text(symbol.group(1)) if symbol else '—','name':text(name.group(1)) if name else '—','sector':text(cells[2]),'appearances':text(cells[3]),'checks':text(cells[4]),'evidence':text(cells[5]),'best_rank':text(cells[6])})
    return result
def summary(period:str)->dict[str,Any]:
    found=sorted(REPORTS.glob(f'Butterfly_{period.title()}_Leadership_*.html'))
    if not found:return {'period':period,'available':False}
    source=found[-1].read_text(encoding='utf-8')
    top=re.search(r"<div class='label'>Top leader</div><div class='value'>\$(.*?)</div>",source,re.S)
    return {'period':period,'available':True,'archive_file':f'{period}-report.html','summary':{'leadership_names':metric(source,'Leadership names'),'leadership_note':metric(source,'Leadership names',True),'observed_scans':metric(source,'Observed scans'),'coverage':metric(source,'Observed scans',True),'eligible_observations':metric(source,'Eligible observations'),'top_leader':text(top.group(1)) if top else '—'},'rows':rows(source),'source_file':found[-1].name}
def page()->str:
    return '''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="theme-color" content="#0b1f33"><meta name="mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-status-bar-style" content="black-translucent"><title>BTH Leadership</title><link rel="icon" href="../favicon.ico"><link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin><link href="https://fonts.googleapis.com/css2?family=Manrope:wght@400;500;600;700;800&display=swap" rel="stylesheet"><style>:root{--canvas:#eef2f6;--paper:#fff;--ink:#0b1f33;--muted:#627386;--line:#dce5ec;--copper:#a9632d;--teal:#087368;--soft:#f8fafc}*{box-sizing:border-box}body{margin:0;background:radial-gradient(900px 450px at 8% -8%,#dcebe9,transparent 68%),var(--canvas);color:var(--ink);font:15px/1.48 Manrope,system-ui,sans-serif}.page{width:min(1280px,calc(100% - 32px));margin:auto;padding:calc(32px + env(safe-area-inset-top)) 0 58px}.back{display:inline-flex;min-height:44px;align-items:center;color:var(--teal);font-size:.8rem;font-weight:800;text-decoration:none}.eyebrow{margin:0 0 8px;color:var(--copper);font-size:.68rem;font-weight:800;letter-spacing:.13em;text-transform:uppercase}h1{margin:0 0 10px;font-size:clamp(2.4rem,6vw,4.6rem);letter-spacing:-.065em;line-height:.95}.lede{max-width:770px;margin:0;color:var(--muted)}.lane-guide,.overview{display:grid;gap:10px}.lane-guide{grid-template-columns:repeat(3,minmax(0,1fr));margin:24px 0}.lane-guide span,.overview>div{padding:13px;border:1px solid var(--line);border-radius:11px;background:var(--paper);font-size:.75rem}.lane-guide b{display:block;font-size:.8rem}.period-bar,.controls{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:16px 0}.period-tabs{display:flex;gap:6px}.period-tabs button,.more,.archive{min-height:40px;padding:8px 12px;border:1px solid #b8cae1;border-radius:8px;background:#fff;color:#264f79;font:800 .78rem Manrope;text-decoration:none}.period-tabs button.active{border-color:#086357;background:#e8f5f2;color:#086357}.overview{grid-template-columns:repeat(4,minmax(0,1fr));margin:12px 0}.overview small,.overview span{display:block;color:var(--muted);font-size:.67rem}.overview b{display:block;margin:3px 0;font-size:1.4rem}.controls{justify-content:flex-start}.controls input,.controls select{min-height:42px;padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:#fff;color:var(--ink);font:inherit}.controls input{width:min(420px,100%)}.controls span{margin-left:auto;color:var(--muted);font-size:.76rem;font-weight:800}.table-shell{overflow:auto;border:1px solid var(--line);border-radius:12px;background:#fff}table{width:100%;border-collapse:collapse;font-size:.77rem}th,td{padding:11px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}th{background:var(--soft);color:var(--muted);font-size:.64rem;letter-spacing:.06em;text-transform:uppercase}td:nth-child(1),td:nth-child(4),td:nth-child(5),td:nth-child(7){text-align:right;white-space:nowrap}td span{display:block;color:var(--muted);font-size:.71rem}.mobile-list{display:none}.more{display:block;margin:12px auto 0}footer{margin-top:22px;color:var(--muted);font-size:.72rem}.empty{padding:20px;color:var(--muted)}@media(max-width:760px){.page{width:min(100% - 24px,1280px);padding-top:calc(22px + env(safe-area-inset-top))}.lane-guide,.overview{grid-template-columns:1fr}.period-bar{align-items:flex-start;flex-direction:column}.controls{flex-wrap:wrap}.controls input{width:100%}.controls select{max-width:100%}.controls span{margin-left:0}.table-shell{display:none}.mobile-list{display:grid;gap:9px}.lead-card{padding:13px;border:1px solid var(--line);border-radius:10px;background:#fff}.lead-title{display:flex;justify-content:space-between;gap:8px}.lead-title strong{display:block;color:#183d64}.lead-title span{display:block;color:var(--muted);font-size:.76rem}.lead-title>b{color:var(--muted);font-size:.72rem}.lead-card p{margin:8px 0;color:var(--muted);font-size:.73rem}.lead-metrics{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}.lead-metrics span{font-size:.65rem;color:var(--muted)}.lead-metrics b{display:block;color:var(--ink);font-size:.8rem}.lead-card small{display:block;margin-top:9px;color:#42617c;font-size:.68rem}}</style></head><body><main class="page"><a class="back" href="../">← BTH Research</a><div id="leadership-app"></div><footer style="margin-top:22px;color:var(--muted);font-size:.72rem">Version 1.0.0</footer></main><script src="../leadership-app.js"></script><script defer src="/_vercel/insights/script.js"></script></body></html>'''
def atomic(path:Path,content:str)->None:
    tmp=path.with_suffix(path.suffix+'.tmp');tmp.write_text(content,encoding='utf-8');tmp.replace(path)
def publish_leadership()->dict[str,Any]:
    OUTPUT.mkdir(parents=True,exist_ok=True)
    reports=[summary('weekly'),summary('monthly')]
    for report in reports:
        if report['available']:
            shutil.copyfile(REPORTS/report['source_file'],OUTPUT/report['archive_file'])
            atomic(OUTPUT/f"{report['period']}.json",json.dumps({k:v for k,v in report.items() if k!='source_file'},indent=2)+'\n')
    manifest={'reports':[{'period':r['period'],'available':r['available'],**(r.get('summary') or {})} for r in reports],'lane':'Leadership','disclaimer':'Separate from BTH RSI research and Signal Leads.'}
    atomic(OUTPUT/'manifest.json',json.dumps(manifest,indent=2)+'\n');atomic(OUTPUT/'index.html',page());return manifest
if __name__=='__main__':print(json.dumps(publish_leadership(),indent=2))
