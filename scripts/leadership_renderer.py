#!/usr/bin/env python3
"""Publish native BTH Leadership data and views from validated period reports."""
from __future__ import annotations
import html, json, os, re
from pathlib import Path
from typing import Any

from theme import shell

BASE=Path(__file__).resolve().parent
REPORTS=Path(os.environ.get('BUTTERFLY_REPORTS_DIR') or BASE/'reports')
OUTPUT=Path(os.environ.get('BUTTERFLY_LEADERSHIP_OUTPUT') or BASE.parent/'leadership')

def text(value:str)->str:
    return html.unescape(re.sub(r'\s+',' ',re.sub(r'<[^>]+>',' ',value))).strip()
def metric(source:str,label:str,note:bool=False)->str:
    pattern=rf"<div class='metric'><div class='label'>{re.escape(label)}</div><div class='value'>.*?</div>" + (r"<div class='note'>(.*?)</div>" if note else r"")
    if not note: pattern=rf"<div class='metric'><div class='label'>{re.escape(label)}</div><div class='value'>(.*?)</div>"
    match=re.search(pattern,source,re.S)
    return text(match.group(1)) if match else 'n/a'
def rows(source:str)->list[dict[str,str]]:
    body=re.search(r'<table>.*?<tbody>(.*?)</tbody>',source,re.S)
    if not body:return []
    result=[]
    for raw in re.findall(r'<tr>(.*?)</tr>',body.group(1),re.S):
        cells=re.findall(r'<td[^>]*>(.*?)</td>',raw,re.S)
        if len(cells)!=7:continue
        symbol=re.search(r'<strong>\$(.*?)</strong>',cells[1],re.S)
        name=re.search(r"<span class='company'>(.*?)</span>",cells[1],re.S)
        result.append({'rank':text(cells[0]),'symbol':text(symbol.group(1)) if symbol else 'n/a','name':text(name.group(1)) if name else 'n/a','sector':text(cells[2]).replace('Butterfly List / ',''),'appearances':text(cells[3]),'checks':text(cells[4]),'evidence':' · '.join(text(x) for x in re.findall(r'<span class=.badge.>(.*?)</span>',cells[5],re.S)) or text(cells[5]),'best_rank':text(cells[6])})
    return result
def summary(period:str)->dict[str,Any]:
    found=sorted(REPORTS.glob(f'Butterfly_{period.title()}_Leadership_*.html'))
    if not found:return {'period':period,'available':False}
    source=found[-1].read_text(encoding='utf-8')
    top=re.search(r"<div class='label'>Top leader</div><div class='value'>\$(.*?)</div>",source,re.S)
    return {'period':period,'available':True,'archive_file':f'{period}-report.html','summary':{'leadership_names':metric(source,'Leadership names'),'leadership_note':metric(source,'Leadership names',True),'observed_scans':metric(source,'Observed scans'),'coverage':metric(source,'Observed scans',True),'eligible_observations':metric(source,'Eligible observations'),'top_leader':text(top.group(1)) if top else 'n/a'},'rows':rows(source),'source_file':found[-1].name}
def page()->str:
    body='<div id="leadership-app"><p class="empty">Loading</p></div>'
    return shell(page='leadership',title='Butterfly Leadership',heading='Leadership',body=body,root='../',scripts=('leadership.js',))
def report_page(source:str,period:str)->str:
    """Present a period report in the shared shell. Safe to re-apply to its own output."""
    kept=re.search(r'<!--report-->(.*)<!--/report-->',source,re.S)
    if kept:
        inner=kept.group(1)
    else:
        head=re.search(r'<header>(.*?)</header>',source,re.S)
        main=re.search(r'<main>(.*?)<footer>',source,re.S)
        if not head or not main:return source
        made=re.search(r'<footer>(Generated .*? UTC)',source)
        inner=f"<header>{head.group(1)}</header>{main.group(1)}"+(f"<p class='label'>{made.group(1)}</p>" if made else '')
    inner=re.sub(r'(\d{4}-\d{2}-\d{2}) \u2014 (\d{4}-\d{2}-\d{2})',r'\1 to \2',inner)
    inner=inner.replace('>\u2014<','>n/a<').replace('\u2014',', ').replace('Butterfly List / ','')
    body=f'<a class="back" href="./?period={period}">\u2190 Leadership</a><div class="report"><!--report-->{inner}<!--/report--></div>'
    title=f'{period.title()} Leadership'
    return shell(page='leadership',title=f'Butterfly {title} Report',heading=title,body=body,root='../')
def atomic(path:Path,content:str)->None:
    tmp=path.with_suffix(path.suffix+'.tmp');tmp.write_text(content,encoding='utf-8');tmp.replace(path)
def publish_leadership()->dict[str,Any]:
    OUTPUT.mkdir(parents=True,exist_ok=True)
    reports=[summary('weekly'),summary('monthly')]
    for report in reports:
        if report['available']:
            atomic(OUTPUT/report['archive_file'],report_page((REPORTS/report['source_file']).read_text(encoding='utf-8'),report['period']))
            atomic(OUTPUT/f"{report['period']}.json",json.dumps({k:v for k,v in report.items() if k!='source_file'},indent=2)+'\n')
    manifest={'reports':[{'period':r['period'],'available':r['available'],**(r.get('summary') or {})} for r in reports],'lane':'Leadership','disclaimer':'Separate from BTH RSI research and Signal Leads.'}
    atomic(OUTPUT/'manifest.json',json.dumps(manifest,indent=2)+'\n');atomic(OUTPUT/'index.html',page());return manifest
if __name__=='__main__':print(json.dumps(publish_leadership(),indent=2))
