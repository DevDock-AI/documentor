"""Standalone offline pages: one run, or the workflow on its own. Data is embedded as JSON and inserted as text, never as markup."""
from __future__ import annotations

import html
import json

from . import flow

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>__ID__</title>
<style>
:root{color-scheme:light dark;--bg:#fff;--fg:#1b1f24;--mut:#59636e;--line:#d8dee4;--soft:#f5f7f9;--ok:#1a7f37;--bad:#c0272d;--warn:#8a5a00;--acc:#0b62c4;--ai:#d9a400}
@media(prefers-color-scheme:dark){:root{--bg:#14171b;--fg:#e4e8ec;--mut:#9aa5b1;--line:#30363d;--soft:#1c2127;--ok:#57c46b;--bad:#ff7b72;--warn:#e0a83c;--acc:#6cb0ff;--ai:#7a5c00}}
body{font:15px/1.5 system-ui,sans-serif;background:var(--bg);color:var(--fg);margin:0 auto;max-width:1120px;padding:28px 20px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:32px 0 10px}.mut{color:var(--mut)}code{font:13px ui-monospace,monospace;overflow-wrap:anywhere}
.passed,.ok{color:var(--ok)}.failed,.blocked,.budget_exceeded,.interrupted{color:var(--bad)}.unverified,.inherited,.partial,.cached{color:var(--warn)}
dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px 24px;margin:18px 0}dt{color:var(--mut);font-size:13px}dd{margin:0;font-size:18px;font-variant-numeric:tabular-nums}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:6px 12px 6px 0;border-bottom:1px solid var(--line);vertical-align:top}th{font-weight:600;font-size:13px;color:var(--mut)}td.n{font-variant-numeric:tabular-nums;white-space:nowrap}
.bar{position:relative;height:14px;background:var(--soft);min-width:240px}.bar i{position:absolute;top:0;bottom:0;background:var(--acc);min-width:2px}
input,select{font:inherit;color:inherit;background:var(--soft);border:1px solid var(--line);border-radius:6px;padding:6px 10px;margin:0 8px 10px 0}input{width:min(320px,100%)}
details{border-bottom:1px solid var(--line);padding:8px 0}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--soft);padding:10px;margin:8px 0;font-size:12.5px}tr.ev{cursor:pointer}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:14px;margin:12px 0}.card{border:1px solid var(--line);border-radius:10px;padding:14px 16px;background:var(--soft)}.card h4{margin:0 0 6px;font-size:15px}.card p{margin:0}
.rail{list-style:none;padding:0;margin:12px 0}.rail li{position:relative;padding:0 0 10px 52px}.rail li:before{content:'';position:absolute;left:19px;top:36px;bottom:0;border-left:2px solid var(--line)}.rail li:last-child:before{display:none}
.rail a{display:block;border:1px solid var(--line);border-left:6px solid var(--mut);border-radius:10px;padding:9px 14px;color:var(--fg);text-decoration:none}.rail li.ai a{border-left-color:var(--ai)}.rail a:hover,.rail a:focus-visible{outline:2px solid var(--acc)}
.rail .n{position:absolute;left:2px;top:4px;width:32px;height:32px;border-radius:50%;background:var(--bg);border:2px solid var(--mut);display:grid;place-items:center;font-weight:700;font-size:14px}.rail li.ai .n{background:var(--ai);border-color:var(--ai)}
.rail .t{font-size:16px}.rail .t code{color:var(--mut);font-size:12px;margin-left:6px}.rail .d{display:block;color:var(--mut);font-size:14px;margin:2px 0 4px}.rail li.side{color:var(--mut);font-size:14px;padding-bottom:14px}.rail li.side a{display:inline;border:0;padding:0;color:var(--acc)}.rail .off{opacity:.45}
.legend{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:8px 20px;border:1px solid var(--line);border-radius:10px;padding:12px 16px;margin:10px 0;font-size:14px}.legend div{display:flex;gap:8px;align-items:baseline}.legend .chip{flex:none}.chip.code{background:var(--soft);border-color:var(--mut)}
.chip{display:inline-block;font-size:12px;padding:1px 8px;border-radius:10px;border:1px solid var(--line);margin:2px 6px 0 0;white-space:nowrap}.chip.ai{background:var(--ai);border-color:var(--ai)}.chip.stop{color:var(--bad);border-color:var(--bad)}.chip.loop{color:var(--ok);border-color:var(--ok)}
.trio{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px}.trio h4{margin:0 0 4px;font-size:14px}.trio pre{max-height:360px;overflow:auto;border-radius:6px;margin:0}
.step{border:1px solid var(--line);border-left:6px solid var(--mut);border-radius:10px;margin:18px 0;padding:16px 20px;scroll-margin-top:16px}.step.ai{border-left-color:var(--ai)}.step:target{box-shadow:0 0 0 2px var(--acc)}.step.off{opacity:.6}
.top{display:flex;flex-wrap:wrap;align-items:center;gap:4px 10px}.top h3{font-size:19px;margin:0}.top code{color:var(--mut)}.step p{margin:8px 0;max-width:80ch}.step h4{font-size:13px;color:var(--mut);margin:12px 0 4px}.step ul{margin:0;padding-left:18px}
dl.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px 22px;margin:10px 0}dl.facts dd{font-size:15px}dl.facts dt{font-weight:600}
.ask{border-top:1px solid var(--line);padding:10px 0 2px;margin-top:10px}.step pre{max-height:340px;overflow:auto;border-radius:6px;margin:6px 0}.msg{border-left:3px solid var(--acc);padding-left:12px;margin:10px 0}.msg code{font-weight:600}.step details{border:0;padding:4px 0}
summary{cursor:pointer}
</style></head><body><main id="m"></main><script type="application/json" id="d">__DATA__</script><script>
const D=JSON.parse(document.getElementById('d').textContent),S=D.summary||{},R=D.run||{},m=document.getElementById('m');
const el=(t,a={},...k)=>{const e=document.createElement(t);for(const[x,y]of Object.entries(a))x==='on'?e.onclick=y:x==='style'?e.style.cssText=y:e.setAttribute(x,y);e.append(...k.map(x=>x instanceof Node?x:String(x??'')));return e};
const row=(c,t='td')=>el('tr',{},...c.map(x=>x instanceof Node&&x.tagName==='TD'?x:el(t,typeof x==='number'?{class:'n'}:{},x)));
const table=(h,r)=>el('div',{class:'scroll'},el('table',{},row(h,'th'),...r.map(x=>x instanceof Node?x:row(x))));
const num=n=>n.toLocaleString('en-US'),usd=v=>v==null?'unknown':'$'+v.toFixed(4);
const list=a=>el('ul',{},...a.map(x=>el('li',{},x)));
const call=e=>el('details',{},el('summary',{},`${e.task}: ${e.resolved||e.model}${e.effort?', effort '+e.effort:''}, ${e.outcome}`+(e.outcome==='cached'?'':`, ${num(Object.values(e.usage||{}).reduce((a,b)=>a+b,0))} tokens, ${usd(e.cost_usd)}`)),e.diagnostic?el('pre',{},e.diagnostic):'',e.prompt?el('details',{},el('summary',{},'Input: task and material'),el('pre',{},e.prompt)):'',e.response?el('details',{},el('summary',{},'Answer'),el('pre',{},JSON.stringify(e.response,null,1).replace(/\\\\n/g,'\\n'))):'');
const pre=t=>el('pre',{tabindex:0},t),F=D.flow,byId=Object.fromEntries(F.steps.map(s=>[s.id,s])),main=F.steps.filter(s=>s.main);
const runs={};for(const e of D.events||[])if(e.kind==='step_end')(runs[e.step]??=[]).push(e);
const card=(t,...k)=>el('div',{class:'card'},el('h4',{},t),el('p',{},...k));
const chip=(c,t)=>el('span',{class:'chip '+c},t);
const chips=s=>[s.asks.length?chip('ai','asks a model'):chip('code','code only'),s.stops?chip('stop','can stop the run'):'',s.loop&&s.id!=='correct'?chip('loop','can be sent back'):''];
const message=t=>{const out=[],re=/^<(\\w+)>\\n([\\s\\S]*?)\\n<\\/\\1>$/gm;let x,at=0;const rest=s=>{if(s.trim())out.push(pre(s.trim()))};while(x=re.exec(t)){rest(t.slice(at,x.index));at=re.lastIndex;out.push(el('div',{class:'msg'},el('code',{},'<'+x[1]+'>'),el('span',{class:'mut'},' '+(F.parts[x[1]]||'')),pre(x[2])))}rest(t.slice(at));return out};
const rail=()=>{const ol=el('ol',{class:'rail'});main.forEach((s,i)=>{
ol.append(el('li',{class:s.asks.length?'ai':''},el('span',{class:'n'},i+1),el('a',{href:'#step-'+s.id,class:D.run&&!runs[s.id]?'off':''},el('span',{class:'t'},el('b',{},s.title),el('code',{},s.id)),el('span',{class:'d'},'→ '+s.gives),...chips(s))));
if(s.id==='snapshot')ol.append(el('li',{class:'side'},'If nothing changed since the last run: ',el('a',{href:'#step-reuse'},'reuse the result'),`, then straight to step ${main.findIndex(x=>x.id==='verify')+1}.`))});return ol};
const legend=()=>el('div',{class:'legend'},...[['ai','asks a model','The step sends a prompt to a model; code checks the answer.'],['code','code only','Plain code, no model.'],['stop','can stop the run','If its check fails, the run ends and nothing is written.'],['loop','can be sent back','A mistake found later is sent back here to be fixed.']].map(([c,t,d])=>el('div',{},chip(c,t),el('span',{},d))));
const explain=()=>{const c=F.contract;
m.append(el('div',{class:'cards'},card('You give','The path of a Go or PHP repository, and a .env file that says which models to use.'),card('You get','A guide in documentor/, Swagger comments above the handlers, swagger.json, a Postman collection, and a trace of every step.'),card('It never','Changes code: only comments are added. Writes anything when a check fails. Uses a model answer that code has not checked.')));
m.append(el('h2',{},'The steps, in order'),legend(),el('p',{class:'mut'},'Select a step to see its input, output, rules and prompts.'),rail());
m.append(el('h2',{},'When something goes wrong'),el('div',{class:'cards'},
card('A model call fails',`The server rejects the answer, cuts it off or does not answer. The same call is sent again up to ${F.retries} times, with the reason added; then once more without the strict JSON format. If that fails too, the step fails.`),
card('A check finds a mistake',`The step “Send failures back” (correct) gives the exact reason to the step that wrote the wrong text, and the run continues from there. At most ${F.rounds} rounds; then unproven text is removed instead of rewritten.`),
card('A rule cannot be met','The run stops and writes nothing: the original fails its own tests, someone edited a generated file, or a requirement of the assignment is not met. The reason is printed.')));
if(c)m.append(el('h2',{},'What is a contract?'),el('p',{},'A contract is a short, exact description of one endpoint: which parameters it takes, with their type, limits and default, and which status codes it returns, and when. A model writes it as JSON. Code then checks every item against the source code and against the running service. Only a checked contract is turned into Swagger comments and documentation.'),
el('div',{class:'trio'},el('div',{},el('h4',{},'1. The route, found by the scanner'),pre('GET /products/{id}\\nhandler: product()\\nin internal/httpapi')),el('div',{},el('h4',{},'2. The contract, written by a model'),pre(c.contract)),el('div',{},el('h4',{},'3. The comment, written by code from it'),pre(c.comment))),
el('p',{class:'mut'},'Every “quote” must exist word for word in the source, or the contract is rejected and written again. Shortened from the example run on catalog-poc.'));
m.append(el('h2',{},'Each step in detail'))};
const fact=(k,v)=>v?el('div',{},el('dt',{},k),el('dd',{},v)):'';
const ask=a=>{const e=typeof a.example==='number'?D.events.find(x=>x.id===a.example):a.example;
return el('details',{class:'ask'},el('summary',{},el('b',{},'Prompt: '+a.name),el('span',{class:'mut'},' · '+a.when)),
el('p',{},'Model: '+a.roles.join('; ')+'. It gets: '+a.sees.charAt(0).toLowerCase()+a.sees.slice(1)+'.'),
el('h4',{},'Instructions (the system prompt, the same for every call)'),pre(a.system),
el('h4',{},e?`Message: a real one from ${D.run?'this run':'the example run'} (“${e.task}”)`:'Message'),...(e?message(e.prompt):[el('p',{class:'mut'},'This call was not needed in '+(D.run?'this run':'the example run')+', so there is no real message to show.')]),
el('details',{},el('summary',{},'Required shape of the answer (JSON schema)'),pre(a.schema)),
e?el('h4',{},'Answer of the model, before code checks it'):'',e?pre(JSON.stringify(e.response,null,1).replace(/\\\\n/g,'\\n')):'')};
const name=b=>b==='end'?el('b',{},'end of the run'):el('a',{href:'#step-'+b},byId[b].title);
const flow=()=>{if(D.run)m.append(el('h2',{},'Steps'),legend(),rail());else explain();
for(const s of F.steps){const r=runs[s.id]||[],ev=(D.events||[]).filter(e=>e.step===s.id),calls=ev.filter(e=>e.kind==='model_call'),notes=ev.filter(e=>['check','decision','failure','correction','gap'].includes(e.kind)),ai=s.asks.length>0;
m.append(el('section',{class:'step'+(ai?' ai':'')+(D.run&&!r.length?' off':''),id:'step-'+s.id},el('div',{class:'top'},el('h3',{},s.title),el('code',{},s.id),...chips(s),el('span',{class:'mut'},D.run?(r.length?`${r.length>1?r.length+' times, ':''}${(r.reduce((a,e)=>a+e.ms,0)/1000).toFixed(1)} s${calls.length?', '+calls.length+' model calls':''}`:'not used in this run'):'')),
el('p',{},s.does),
el('dl',{class:'facts'},fact('Input',s.gets),fact('Output',s.gives),fact('Stops the run when',s.stops),fact('Tools',s.tools.join(', ')),fact('Retry',ai?`A failed model call is sent again up to ${F.retries} times, then once without strict JSON.`+(s.loop?' A rejected answer comes back through “Send failures back”.':''):s.loop&&s.id!=='correct'?'A failed check comes back through “Send failures back”.':'')),
el('h4',{},'Then'),el('ul',{},...s.next.map(([b,t])=>el('li',{},t==='always'?'':'if '+t+' → ',name(b)))),
s.rules.length?el('details',{},el('summary',{},`Rules that code checks here (${s.rules.length})`),list(s.rules)):'',
...s.asks.map(ask),
calls.length?el('h4',{},'All model calls in this run'):'',...calls.map(call),notes.length?el('details',{},el('summary',{},`Checks and decisions in this run (${notes.length})`),list(notes.map(e=>el('span',{class:e.outcome||''},`${e.kind}: ${e.name} ${e.outcome||''} ${(e.detail||'').slice(0,300)}`)))):''))}
const open=()=>{const t=location.hash.startsWith('#step-')&&document.getElementById(location.hash.slice(1));if(t)t.scrollIntoView()};addEventListener('hashchange',open);setTimeout(open)};
if(!D.run){m.append(el('h1',{},'How documentor works'),el('p',{class:'mut'},'It documents a Go or PHP service in 11 steps. Models propose; code checks every answer and decides.'));flow()}else{
m.append(el('h1',{},R.project||'Run'),el('div',{class:'mut'},el('b',{class:R.status},R.status),' · ',el('code',{},R.id),' · source ',el('code',{},(R.head||'').slice(0,12)||'no commit'),R.dirty?' with local changes':'',' · ',R.started));
if(R.reason)m.append(el('pre',{},R.reason));
const known=S.model_calls-S.calls_without_cost,cost=S.model_calls&&!known?'unknown':usd(S.cost_usd)+(S.calls_without_cost?' (partial)':'');
m.append(el('dl',{},...[['Elapsed',S.seconds+' s'],['Model calls',S.model_calls+(S.cached_calls?' + '+S.cached_calls+' cached':'')],['Tokens',num(S.total_tokens)],['Cost',cost],['Corrections',S.corrections],['Retries',S.retries],['Tool calls',S.tool_calls],['Changed files',(R.changed||[]).length]].map(([a,b])=>el('div',{},el('dt',{},a),el('dd',{},b)))));
m.append(el('div',{class:'mut'},S.cost_basis.length?'Cost basis: '+S.cost_basis.join('; ')+'. ':'',S.calls_without_usage?S.calls_without_usage+' call(s) reported no usage.':''));
flow();
const Q='requirement: ',A=(R.checks||[]).filter(c=>c.name.startsWith(Q));R.checks=(R.checks||[]).filter(c=>!c.name.startsWith(Q));
if(A.length)m.append(el('h2',{},'Strict requirements'),table(['Requirement','Result','Detail'],A.map(c=>[c.name.slice(Q.length),el('td',{class:c.outcome},c.outcome),c.detail||''])));
if((R.checks||[]).length)m.append(el('h2',{},'Checks'),table(['Check','Result','Detail'],R.checks.map(c=>[c.name,el('td',{class:c.outcome},c.outcome),c.detail||''])));
const steps=[];for(const e of D.events){if(e.kind==='step_end')steps.push({n:e.step,s:e.at-e.ms/1000,d:e.ms/1000,o:e.outcome})}
const T=Math.max(S.seconds,.1);m.append(el('h2',{},'Timeline'),table(['Step','Seconds',''],steps.map(s=>row([s.n,+s.d.toFixed(1),el('td',{style:'width:65%'},el('div',{class:'bar'},el('i',{style:`left:${Math.max(0,s.s/T*100)}%;width:${s.d/T*100}%`})))]))));
const M=Object.entries(S.by_model);if(M.length)m.append(el('h2',{},'Models'),table(['Model','Roles','Calls','Tokens','Cost'],M.map(([k,v])=>[k,v.roles.join(', '),v.calls,num(v.tokens),usd(v.cost_usd)])));
const C=D.events.filter(e=>['failure','correction','review_finding'].includes(e.kind));
if(C.length){m.append(el('h2',{},'Findings and corrections'));for(const e of C)m.append(el('details',{},el('summary',{},`#${e.id} ${e.kind.replace('_',' ')}: ${e.name} ${e.outcome||''}`),el('pre',{},e.detail||'')))}
if((R.changed||[]).length)m.append(el('h2',{},'Changed files'),el('details',{},el('summary',{},R.changed.length+' files'),...R.changed.map(f=>el('div',{},el('code',{},f)))));
m.append(el('h2',{},'Events'));
const q=el('input',{placeholder:'Search path, model, id, error','aria-label':'Search events'}),k=el('select',{'aria-label':'Kind'}),o=el('select',{'aria-label':'Outcome'}),md=el('select',{'aria-label':'Model'}),b=el('div');
const fill=(s,n,v)=>s.append(el('option',{value:''},n),...[...new Set(v.filter(Boolean))].sort().map(x=>el('option',{value:x},x)));
fill(k,'All kinds',D.events.map(e=>e.kind));fill(o,'All outcomes',D.events.map(e=>e.outcome));fill(md,'All models',D.events.map(e=>e.resolved||e.model));
const draw=()=>{const s=q.value.toLowerCase(),r=D.events.filter(e=>(!k.value||e.kind===k.value)&&(!o.value||e.outcome===o.value)&&(!md.value||(e.resolved||e.model)===md.value)&&(!s||('#'+e.id+' '+JSON.stringify(e)).toLowerCase().includes(s)));
b.replaceChildren(el('div',{class:'mut'},r.length+' of '+D.events.length),table(['Id','At','Step','Kind','What','Outcome'],r.map(e=>{const t=el('tr',{class:'ev',tabindex:0},...[e.id,e.at,e.step,e.kind,e.task||e.tool||e.name||'',e.outcome||(e.exit_code!=null?'exit '+e.exit_code:'')].map((x,i)=>el('td',i===5?{class:e.outcome||''}:{},x)));const open=()=>{if(t.nextSibling?.className==='more')t.nextSibling.remove();else t.after(el('tr',{class:'more'},el('td',{colspan:6},el('pre',{},JSON.stringify(e,null,1)))))};t.onclick=open;t.onkeydown=x=>{if(x.key==='Enter')open()};return t})))};
[q,k,o,md].forEach(x=>x.oninput=draw);m.append(q,k,o,md,b);draw()}
</script></body></html>
"""


def _page(doc: dict, title: str) -> str:
    data = json.dumps(doc, ensure_ascii=False).replace("<", "\\u003c")
    return PAGE.replace("__ID__", html.escape(title)).replace("__DATA__", data)


def render(doc: dict, cfg) -> str:
    return _page(doc | {"flow": flow.data(cfg, doc["events"])}, "Run " + doc["run"]["id"])


def explain(cfg) -> str:
    """The workflow without a run."""
    return _page({"flow": flow.data(cfg)}, "How documentor works")
