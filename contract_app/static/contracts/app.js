'use strict';
const csrf=()=>document.querySelector('[name=csrfmiddlewaretoken]')?.value;
for(const form of document.querySelectorAll('.api-form')){
 form.addEventListener('submit',async event=>{
  event.preventDefault();const status=form.querySelector('.form-status'),button=form.querySelector('button');button.disabled=true;status.textContent='Saving…';
  try{
   const data={};for(const el of form.elements){if(!el.name||el.name==='csrfmiddlewaretoken')continue;if(el.dataset.type==='list'){data[el.name] ||= [];if(el.checked)data[el.name].push(el.value);continue;}let value=el.value;if(el.dataset.type==='number')value=Number(value);if(el.dataset.type==='boolean')value=el.checked;if(el.dataset.type==='json')value=JSON.parse(value);if(el.dataset.lastDay&&value){const day=new Date(value+'T00:00:00Z');day.setUTCDate(day.getUTCDate()+1);value=day.toISOString().slice(0,10);}if(el.dataset.null&&value==='')value=null;data[el.name]=value;}
   const headers={'Content-Type':'application/json','X-CSRFToken':csrf()};
   if(form.dataset.job){form.dataset.idempotencyKey ||= crypto.randomUUID();headers['Idempotency-Key']=form.dataset.idempotencyKey;}
   const r=await fetch(form.dataset.endpoint,{method:form.dataset.method||'POST',headers,body:JSON.stringify(data)});const result=await r.json();
   if(!r.ok){status.className='form-status error';status.textContent=(r.status===409?'The record changed. Your entered values are preserved. Compare with the current agreement in a new tab before resubmitting. ':'')+(result.message||result.code||'Request failed')+' '+JSON.stringify(result.field_errors||{});return;}
   status.className='form-status notice';status.textContent=result.job_id?'Started. The list below updates when it finishes.':'Saved. Reloading current record…';if(!result.job_id){try{sessionStorage.setItem('df-saved',form.dataset.endpoint);}catch(_){}location.reload();}else followJob(result.job_id);
  }catch(error){status.className='form-status error';status.textContent='Request could not be completed. Your input is retained. '+error.message;}finally{button.disabled=false;}
 });
}

// Follow a started job and reload when it is no longer waiting or running (about one minute at most).
async function followJob(id){for(let i=0;i<30;i++){await new Promise(r=>setTimeout(r,2000));try{const r=await fetch('/api/v1/jobs/'+encodeURIComponent(id),{credentials:'same-origin'});if(!r.ok)return;const job=await r.json();if(!['pending','running','retry'].includes(job.status)){location.reload();return;}}catch(_){return;}}}
// After a save reloads the page, say so next to the form that was saved.
try{const saved=sessionStorage.getItem('df-saved');if(saved){sessionStorage.removeItem('df-saved');const form=[...document.querySelectorAll('.api-form')].find(f=>f.dataset.endpoint===saved);const status=form?.querySelector('.form-status');if(status){status.className='form-status notice';status.textContent='Saved.';form.closest('details')?.setAttribute('open','');}}}catch(_){}

// Keep source values literal: presentation must not infer applicability or money.
const datedForm=document.getElementById('dated-form');
const datedCategories={payment:'Payment terms',prices:'Prices & discounts',rebates:'Rebate',promotions:'Promotion',funding:'Supplier funding',consignment:'Commission (consignment)',returns:'Returns',obligations:'Other obligations',renewal:'Contract period & notice',other:'Other clause'};
const datedObject=value=>value!==null&&typeof value==='object'&&!Array.isArray(value);
const datedLabel=key=>{const text=String(key).replaceAll('_',' ');return text.charAt(0).toUpperCase()+text.slice(1);};
function datedText(parent,tag,text){const node=document.createElement(tag);node.textContent=text;parent.append(node);return node;}
function datedValue(parent,value,depth=0){
 if(value===null||value===undefined){datedText(parent,'span','Not specified');return;}
 if(typeof value!=='object'){datedText(parent,'span',value===''?'Empty text':String(value));return;}
 if(depth>8){datedText(parent,'pre',JSON.stringify(value,null,2)).className='readable-fallback';return;}
 if(Array.isArray(value)){
  if(!value.length){datedText(parent,'span','No entries recorded');return;}
  const list=document.createElement('ol');list.className='term-values';for(const item of value){const li=document.createElement('li');datedValue(li,item,depth+1);list.append(li);}parent.append(list);return;
 }
 const entries=Object.entries(value);if(!entries.length){datedText(parent,'span','No fields recorded');return;}
 const list=document.createElement('dl');list.className='term-fields';for(const [key,item] of entries){datedText(list,'dt',datedLabel(key));const dd=document.createElement('dd');datedValue(dd,item,depth+1);list.append(dd);}parent.append(list);
}
function datedScope(parent,scope){
 if(!scope){datedText(parent,'p','Scope: Not specified');return;}
 if(!Object.keys(scope).length){datedText(parent,'p','Scope: No fields recorded');return;}
 for(const [key,selector] of Object.entries(scope)){
  if(['items','stores','channels'].includes(key)&&datedObject(selector)&&((selector.kind==='all'&&!('values' in selector))||(selector.kind==='listed'&&Array.isArray(selector.values)&&selector.values.every(v=>typeof v==='string'||(datedObject(v)&&typeof v.identifier==='string'&&v.identifier.length>0&&typeof v.identifier_type==='string'&&v.identifier_type.length>0))))){
   const value=selector.kind==='all'?'All':selector.values.map(v=>typeof v==='string'?v:datedObject(v)?v.identifier+' ('+v.identifier_type+(v.other_label?': '+v.other_label:'')+')':String(v)).join(', ');
   datedText(parent,'p',datedLabel(key)+': '+(value||'No entries recorded'));
   const extra=Object.fromEntries(Object.entries(selector).filter(([field])=>!['kind','values'].includes(field)));if(Object.keys(extra).length)datedValue(parent,{[key]:extra});
   // Unknown item-selector attributes remain readable without repeating known identity fields.
   for(const item of selector.values||[])if(datedObject(item)){if('other_label' in item&&(item.other_label===null||item.other_label===''))datedValue(parent,{[key]:{other_label:item.other_label}});const unknown=Object.fromEntries(Object.entries(item).filter(([field])=>!['identifier','identifier_type','other_label'].includes(field)));if(Object.keys(unknown).length)datedValue(parent,{[key]:unknown});}
  }else datedValue(parent,{[key]:selector});
 }
}
// POC reader summaries: literal source values only; no arithmetic or inferred applicability.
const datedDirection={payable_to_supplier:'Buyer pays supplier',receivable_from_supplier:'Supplier pays buyer'};
// Display-only digit grouping for summaries; the full record keeps the exact source string.
const datedGroup=v=>{const t=String(v);return /^\d+(\.\d+)?$/.test(t)?t.replace(/^\d+/,d=>d.replace(/\B(?=(\d{3})+(?!\d))/g,',')):t;};
const datedUnits=(n,unit)=>n+' '+unit+(String(n)==='1'?'':'s');
const datedMoney=m=>datedObject(m)&&m.amount!=null?(m.currency?m.currency+' ':'')+datedGroup(m.amount):null;
const datedAmount=v=>!datedObject(v)?null:v.kind==='fixed'?datedMoney(v.money):v.kind==='percentage'?v.rate+' %'+(v.base?' of '+v.base:''):v.kind==='formula'?v.formula_text:null;
function datedSummary(tv){
 const parts=[];const add=x=>{if(x!==null&&x!==undefined&&x!=='')parts.push(String(x));};
 switch(tv.category){
  case 'payment':add(tv.net_days!=null?'Net '+tv.net_days+' days':null);add(tv.due_rule);add(tv.early_discount_rate!=null?tv.early_discount_rate+' % early-payment discount'+(tv.early_discount_days!=null?' within '+tv.early_discount_days+' days':''):null);add(tv.currency);break;
  case 'rebates':if(Array.isArray(tv.tiers))add(tv.tiers.filter(datedObject).map(t=>(t.rate!=null?t.rate+' %':'Rate not stated')+(t.threshold?.kind==='money'?' from '+datedMoney({amount:t.threshold.value,currency:t.threshold.currency}):t.threshold?.kind==='quantity'?' from '+t.threshold.value+' '+t.threshold.unit:'')).join('; '));
   add(tv.calculation_mode&&tv.calculation_mode!=='unknown'?tv.calculation_mode:null);add(tv.settlement_form?.kind?datedLabel(tv.settlement_form.kind).toLowerCase():null);add(datedDirection[tv.direction]);break;
  case 'funding':add(datedLabel(tv.subtype||'funding'));add(datedAmount(tv.value));add(datedDirection[tv.direction]);break;
  case 'consignment':add(datedLabel(tv.model||'consignment'));add(tv.commission?.kind==='flat'&&tv.commission.rate!=null?tv.commission.rate+' % commission':null);add(tv.commission_base?'on '+tv.commission_base:null);break;
  case 'returns':add(tv.eligibility);add(tv.return_window?.kind==='relative'?datedUnits(tv.return_window.duration.value,tv.return_window.duration.unit)+' from '+tv.return_window.anchor:null);break;
  case 'renewal':add(tv.auto_renewal===true?'Renews automatically'+(tv.renewal_period?' for '+datedUnits(tv.renewal_period.value,tv.renewal_period.unit):''):tv.auto_renewal===false?'No automatic renewal':null);add(tv.notice_period?datedUnits(tv.notice_period.value,tv.notice_period.unit)+' notice':null);break;
  case 'prices':add(Array.isArray(tv.lines)?tv.lines.length+' price line'+(tv.lines.length===1?'':'s'):null);break;
  case 'promotions':add(tv.campaign_reference);add(datedMoney(tv.cap)?'cap '+datedMoney(tv.cap):null);break;
  case 'obligations':add(tv.obligation_type);add(datedAmount(tv.value));add(datedDirection[tv.direction]);break;
  case 'other':add(tv.label);break;
 }
 return parts.length?'In short: '+parts.join(' · '):'';
}
const datedPathLabel=path=>String(path||'').split('/').filter(p=>p&&p!=='typed_value').map(p=>/^\d+$/.test(p)?'#'+(Number(p)+1):datedFactLabel(p)).join(' › ')||'Term';
function datedConditionalReason(tv){
 if(tv.conditions===null||tv.exclusions===null)return 'Conditions or exclusions were not recorded, so this term cannot be treated as unconditional. Check the source before applying it.';
 if(tv.conditions?.length||tv.exclusions?.length)return 'This term has conditions or exclusions from the contract. They are not checked automatically: read them before applying the term.';
 return 'This term could not be confirmed as unconditional for this query. Check the source before applying it.';
}
function datedDetails(parent,value,recorded){const details=document.createElement('details');details.className='technical-details';datedText(details,'summary','Technical details');if(recorded){datedText(details,'h5','All recorded fields');datedValue(details,recorded.remaining);if(Object.keys(recorded.extra).length)datedValue(details,recorded.extra);datedText(details,'h5','Stored record');}datedText(details,'pre',JSON.stringify(value,null,2));parent.append(details);}
function datedEvidence(parent,evidence,wording){
 const box=document.createElement('div');box.className='term-evidence';parent.append(box);
 if(!evidence.length){datedText(box,'p','Contract link unavailable').className='help';return;}
 let target=box; // one quote per card; further quotes stay one click away
 for(const [index,item] of evidence.entries()){
  if(index===1){target=document.createElement('details');target.className='more-quotes';datedText(target,'summary','More quotes ('+(evidence.length-1)+')');box.append(target);}
  if(!datedObject(item)){datedValue(target,item);continue;}
  if(item.exact_supporting_text!==wording)datedText(target,'blockquote',item.exact_supporting_text===''?'Empty text':item.exact_supporting_text??'Not specified');
  if(typeof item.document_id==='string'&&item.document_id){
   const page=item.locator?.page;const validPage=Number.isInteger(page)&&page>0;
   const link=datedText(target,'a','Open contract'+(validPage?', page '+page:item.locator?.paragraph!==undefined?', paragraph '+String(item.locator.paragraph):''));
   link.href='/documents/'+encodeURIComponent(item.document_id)+'/preview/'+(validPage?'?'+new URLSearchParams({page:String(page)}):'');link.target='_blank';link.rel='noopener';
  }else datedText(target,'p','Contract link unavailable').className='help';
  if(Number.isInteger(item.locator?.page)&&item.locator?.paragraph!==undefined)datedText(target,'p','Paragraph '+String(item.locator.paragraph)+' (source location; preview opens the page)').className='help';
  if(item.transcription)datedText(target,'p',{human_transcribed:'Quote entered by a contract controller',model_quote_checked_by_reviewer:'Quote proposed by AI, checked against the page by a contract controller'}[item.transcription]||'Quote proposed by extraction, checked by a contract controller').className='help';
  const extra=Object.fromEntries(Object.entries(item).filter(([key])=>!['citation_id','document_id','locator','exact_supporting_text','transcription'].includes(key)));
  const locatorExtra=datedObject(item.locator)?Object.fromEntries(Object.entries(item.locator).filter(([key,value])=>key!=='kind'&&!(typeof item.document_id==='string'&&item.document_id&&['page','paragraph'].includes(key)&&Number.isInteger(value)&&value>0))):{};
  if(Object.keys(locatorExtra).length)extra.location_details=locatorExtra;
  if(Object.keys(extra).length)datedValue(target,extra);
 }
}
function datedValidate(data){
 if(!datedObject(data)||typeof data.review_pending!=='boolean')throw new Error('Malformed response');
 for(const key of ['unconditional','conditional_unevaluated','conflicts','pending_supersession','unresolved_warnings','query_warnings','source_warnings'])if(!Array.isArray(data[key]))throw new Error('Malformed response');
 for(const key of ['conflicts','pending_supersession','unresolved_warnings','query_warnings'])if(!data[key].every(datedObject))throw new Error('Malformed response');
 // Ingestion emits safe string codes; compatible structured warnings remain readable.
 if(!data.source_warnings.every(row=>typeof row==='string'||datedObject(row)))throw new Error('Malformed response');
 for(const row of [...data.unconditional,...data.conditional_unevaluated])if(!datedObject(row)||!datedObject(row.typed_value)||!(row.scope===null||datedObject(row.scope))||!Array.isArray(row.evidence))throw new Error('Malformed response');
}
// Readable dates (1 Oct 2026), as in Coming up; the data stays ISO.
const datedDay=iso=>{const m=/^(\d{4})-(\d{2})-(\d{2})$/.exec(iso||'');return m?Number(m[3])+' '+['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][Number(m[2])-1]+' '+m[1]:iso;};
// Readable term facts (Details fold): Finance words, one aligned list, repeated items as a small table.
// Display only; the stored record stays literal and complete under Technical details.
const datedFactLabels={net_days:'Net days',due_rule:'Due rule',early_discount_rate:'Early-payment discount (%)',early_discount_days:'Early-payment discount within (days)',instalments:'Instalments',prepayment_conditions:'Prepayment conditions',
 base_definition:'Based on',calculation_mode:'Calculation',settlement_form:'Settlement',claim_deadline:'Claim deadline',direction:'Who pays',tiers:'Tiers',
 notice_period:'Notice period',notice_anchor:'Notice counted from',auto_renewal:'Renews automatically',renewal_period:'Renewal period',termination_conditions:'How to terminate',
 eligibility:'What can be returned',return_window:'Return window',authorisation:'Authorisation',fees:'Fees',transport_responsibility:'Transport paid by',
 campaign_reference:'Campaign',funding_split:'Funding split',cap:'Cap',proof_requirements:'Proof required',prices:'Prices',
 subtype:'Type',other_label:'Description',value:'Value',trigger:'Triggered by',caps:'Caps',evidence_requirement:'Evidence required',deadline:'Deadline',
 model:'Model',commission:'Commission',commission_base:'Commission based on',commission_direction:'Commission paid by',minimum_guarantee:'Minimum guarantee',remittance_cadence:'Remittance',stock_ownership:'Stock owned by',returns_responsibility:'Returns handled by',loss_responsibility:'Losses borne by',
 obligation_type:'Obligation',due:'Due',responsible_party:'Responsible',evidence:'Quote',schedule_id:'Price list',lines:'Price lines',label:'Clause',exact_text:'Exact text',attributes:'Attributes',rationale:'Why recorded',
 period:'Period',scope:'Applies to',start:'Start',end_exclusive:'End',currency:'Currency',rate:'Rate (%)',threshold:'From',amount:'Amount',unit:'Unit'};
const datedFactLabel=key=>datedFactLabels[key]||datedLabel(key);
const datedCode=v=>/^[a-z]+(_[a-z]+)*$/.test(v)?(datedDirection[v]||datedLabel(v)):v;
// Internal keys never shown in the readable view.
const datedHidden=new Set(['category','source_wording','conditions','exclusions','unresolved_fields','tier_id','citation_id','line_id','id']);
function datedPlain(key,value,pages,depth=0){
 if(value===null||value===undefined||value==='')return null;
 if(typeof value==='boolean')return value?'Yes':'No';
 if(typeof value==='number')return String(value);
 if(typeof value==='string'){if(/^\d{4}-\d{2}-\d{2}$/.test(value))return datedDay(value);if(['amount','value'].includes(key)&&/^\d+(\.\d+)?$/.test(value))return datedGroup(value);return datedCode(value);}
 if(Array.isArray(value)){
  if(key==='evidence'){const found=value.map(e=>datedObject(e)?pages.get(e.citation_id):null).filter(Boolean);return found.length?'Quote on '+[...new Set(found)].join(', '):null;}
  const items=value.map(v=>datedPlain(key,v,pages,depth+1)).filter(Boolean);return items.length?items.join('; '):null;
 }
 if(depth>4)return JSON.stringify(value);
 const v=value;
 if('amount' in v&&'currency' in v&&Object.keys(v).length<=2)return datedMoney(v);
 if('value' in v&&'unit' in v&&Object.keys(v).length<=2&&!('kind' in v))return datedUnits(v.value,v.unit);
 if(v.kind==='money'&&'value' in v)return 'from '+datedMoney({amount:v.value,currency:v.currency});
 if(v.kind==='quantity'&&'value' in v)return 'from '+v.value+(v.unit?' '+v.unit:'');
 if(['fixed','percentage','formula'].includes(v.kind)&&datedAmount(v))return datedAmount(v);
 if(v.kind==='relative'&&datedObject(v.duration))return datedUnits(v.duration.value,v.duration.unit)+(v.anchor?' from '+v.anchor:'');
 if(v.kind==='all'&&Object.keys(v).length===1)return 'All';
 if('start' in v||'end_exclusive' in v)return [v.start?'from '+datedDay(v.start):null,v.end_exclusive?'ends before '+datedDay(v.end_exclusive):null].filter(Boolean).join(' · ')||null;
 if(Object.keys(v).length===1&&'kind' in v)return datedCode(v.kind);
 const parts=Object.entries(v).filter(([k])=>!datedHidden.has(k)).map(([k,x])=>{const t=datedPlain(k,x,pages,depth+1);return t===null?null:(k==='kind'?t:datedFactLabel(k)+': '+t);}).filter(Boolean);
 return parts.length?parts.join(' · '):null;
}
function datedFactTable(rows,pages){
 const rank=k=>{const i=datedColumnOrder.indexOf(k);return k==='evidence'?99:i<0?50:i;};
 const keys=[...new Set(rows.flatMap(r=>datedObject(r)?Object.keys(r):[]))].filter(k=>!datedHidden.has(k)).sort((a,b)=>rank(a)-rank(b));
 const cell=(k,v)=>{const t=datedPlain(k,v,pages);return t===null?'—':t.replace(/^from /,'').replace(/^Quote on /,'');};
 const table=document.createElement('table');table.className='fact-table';const head=document.createElement('tr');
 for(const k of keys)datedText(head,'th',datedFactLabel(k));table.append(head);
 for(const r of rows){const tr=document.createElement('tr');for(const k of keys)datedText(tr,'td',datedObject(r)?cell(k,r[k]):'—');table.append(tr);}
 return table;
}
const datedFactOrder={payment:['net_days','due_rule','early_discount_rate','early_discount_days','currency','instalments','prepayment_conditions'],
 rebates:['tiers','base_definition','calculation_mode','settlement_form','direction','claim_deadline','period','scope'],
 renewal:['period','auto_renewal','renewal_period','notice_period','notice_anchor','termination_conditions'],
 returns:['eligibility','return_window','authorisation','fees','transport_responsibility'],
 funding:['subtype','other_label','value','direction','trigger','caps','evidence_requirement','deadline'],
 consignment:['model','commission','commission_base','commission_direction','minimum_guarantee','remittance_cadence','stock_ownership','returns_responsibility','loss_responsibility'],
 obligations:['obligation_type','value','direction','trigger','due','responsible_party','evidence'],
 promotions:['campaign_reference','period','prices','funding_split','cap','proof_requirements','scope'],
 prices:['schedule_id','lines'],other:['label','exact_text','attributes','rationale']};
const datedColumnOrder=['threshold','from','amount','rate','value','currency','unit'];
function datedFacts(parent,tv,evidence,notes={}){
 const missing=new Map();const top=path=>String(path||'').split('/').filter(p=>p&&p!=='typed_value');
 for(const r of notes.notStated||[])missing.set(r.path,'Not in the contract'+(r.reason&&r.reason!=='absent'?' ('+datedLabel(r.reason).toLowerCase()+')':'')+(typeof r.source_note==='string'&&r.source_note.trim()&&!/^(No end date stated|Not stated) in the (synthetic )?source/.test(r.source_note.trim())?' · '+r.source_note.trim():''));
 for(const r of notes.notApplicable||[])missing.set(r.path,'Does not apply');
 const rows=new Map();
 const pages=new Map(evidence.filter(datedObject).map(e=>[e.citation_id,Number.isInteger(e.locator?.page)?'page '+e.locator.page:e.locator?.paragraph!==undefined?'paragraph '+e.locator.paragraph:null]).filter(([id,where])=>id&&where));
 const list=document.createElement('dl');list.className='term-facts';
 const order=datedFactOrder[tv.category]||[];const rank=k=>{const i=order.indexOf(k);return i<0?order.length:i;};
 for(const [key,value] of Object.entries(tv).sort(([a],[b])=>rank(a)-rank(b))){
  if(datedHidden.has(key))continue;
  if(Array.isArray(value)&&value.length&&value.every(datedObject)&&key!=='evidence'){datedText(list,'dt',datedFactLabel(key));const dd=document.createElement('dd');dd.append(datedFactTable(value,pages));list.append(dd);continue;}
  const text=datedPlain(key,value,pages);if(text===null)continue;
  datedText(list,'dt',datedFactLabel(key));rows.set(key,datedText(list,'dd',text));
 }
 // A missing part of a field that has a value joins that field's row (Period: from 1 Jan 2026 · End: does not apply).
 for(const [path,text] of missing){
  const parts=top(path),row=parts.length>1?rows.get(parts[0]):null;
  if(row){row.textContent+=' · '+datedFactLabel(parts[parts.length-1])+': '+text.charAt(0).toLowerCase()+text.slice(1);continue;}
  datedText(list,'dt',datedPathLabel(path));datedText(list,'dd',text).className='fact-missing';
 }
 if(notes.wording){datedText(list,'dt','Recorded wording');datedText(list,'dd',notes.wording);}
 if(list.children.length)parent.append(list);
}
function datedRender(out,data){
 datedValidate(data);
 const terms=[...data.unconditional,...data.conditional_unevaluated];const visibleIds=new Set(terms.map(row=>row.stable_term_id).filter(id=>typeof id==='string'));
 if(data.review_pending)datedText(out,'p','Changes waiting for approval. You see the last published version.').className='warning';
 if(data.archived)datedText(out,'p','This agreement is archived. Its terms no longer appear in searches; the contract stays available.').className='warning';
 for(const [key,label] of [['query_warnings','Search limitations'],['source_warnings','The contract file needs checking']]){
  if(!data[key].length)continue;const notice=document.createElement('section');notice.className='warning';datedText(notice,'h3',label);for(const warning of data[key])datedValue(notice,warning);out.append(notice);
 }
 const emptyDiagnostics=[];
 const datedEmptyNames={'Unclear clauses':'unclear clauses','Replaced — new version waiting for approval':'replaced terms','Conflicting terms':'conflicts','Conditional terms — check before applying':'conditional terms'};
 for(const [key,label] of Object.entries({unresolved_warnings:'Unclear clauses',pending_supersession:'Replaced — new version waiting for approval',conflicts:'Conflicting terms',conditional_unevaluated:'Conditional terms — check before applying',unconditional:'Approved terms'})){
  // Workflow-ux WF08: empty diagnostics collapse into one line; reviewed terms always render.
  if(key!=='unconditional'&&!data[key].length){emptyDiagnostics.push(label);continue;}
  if(key==='unconditional'&&emptyDiagnostics.length)datedText(out,'p','No '+emptyDiagnostics.map(l=>datedEmptyNames[l]||l.toLowerCase()).join(', ')+' for this date. This does not prove that none exist.').className='muted dated-empty-summary';
  const section=document.createElement('section');section.className='dated-section';datedText(section,'h3',label);
  if(!data[key].length)datedText(section,'p','None.').className='muted';
  for(const row of data[key]){
   const card=document.createElement('article');card.className=key==='unconditional'?'term-card row':'term-card row warning';let recorded=null;
   const isTerm=key==='unconditional'||key==='conditional_unevaluated';if(isTerm&&typeof row.stable_term_id==='string')card.id='dated-term-'+row.stable_term_id;
   datedText(card,'h4',datedCategories[row.category]||datedLabel(row.category||row.reason||row.kind||'Review required'));
   if(isTerm){
    const tv=datedObject(row.typed_value)?row.typed_value:{};
    datedText(card,'p',key==='unconditional'?'Approved':'Conditional — check before applying').className='badge';
    const summary=datedSummary({...tv,category:tv.category??row.category});if(summary)datedText(card,'p',summary).className='term-summary';
    const simpleScope=datedObject(row.scope)&&Object.keys(row.scope).length===3&&['items','stores','channels'].every(k=>datedObject(row.scope[k])&&row.scope[k].kind==='all'&&Object.keys(row.scope[k]).length===1);
    datedText(card,'p',(row.effective_from?'Valid from '+datedDay(row.effective_from):'Start not specified')+(row.effective_to?' · ends before '+datedDay(row.effective_to):' · no end date recorded')+(simpleScope?' · all items, stores and channels':'')).className='term-meta';
    if(!simpleScope)datedScope(card,row.scope);
    if(row.applicability_warning)datedText(card,'p',row.applicability_warning).className='warning';
    if(key==='conditional_unevaluated')datedText(card,'p',datedConditionalReason(tv)).className='warning';
    const evidence=Array.isArray(row.evidence)?row.evidence:[];
    const quoted=evidence.some(item=>datedObject(item)&&typeof item.exact_supporting_text==='string'&&item.exact_supporting_text.trim());
    if(!quoted)datedText(card,'blockquote',tv.source_wording===''?'Empty text':tv.source_wording??'No wording recorded').className='term-wording';
    datedEvidence(card,evidence,quoted?undefined:tv.source_wording);
    for(const field of ['conditions','exclusions'])if(Array.isArray(tv[field])&&tv[field].length){datedText(card,'h5',datedLabel(field));datedValue(card,tv[field]);}
    // "Not applicable" is not "not stated": keep them apart. An open end date is already said on the validity line.
    const reasons=(Array.isArray(tv.unresolved_fields)?tv.unresolved_fields:[]).filter(datedObject);
    const notStated=reasons.filter(r=>r.reason!=='not_applicable'),notApplicable=reasons.filter(r=>r.reason==='not_applicable'&&!(r.path==='/effective_to'&&!row.effective_to));
    const all=document.createElement('details');all.className='term-all-fields';datedText(all,'summary','Details');
    // Recorded wording only when it differs from the quote shown above.
    const wording=typeof tv.source_wording==='string'&&tv.source_wording.trim()&&quoted&&!evidence.some(e=>datedObject(e)&&e.exact_supporting_text===tv.source_wording)?tv.source_wording:null;
    datedFacts(all,tv,evidence,{notStated,notApplicable,wording});
    card.append(all);
    // Every recorded field, literally, for audit and IT: under Technical details, not in the Finance view.
    const remaining=Object.fromEntries(Object.entries(tv).filter(([field])=>field!=='source_wording'));
    const extra=Object.fromEntries(Object.entries(row).filter(([field])=>!['typed_value','scope','evidence','effective_from','effective_to','applicability_warning','id','stable_term_id','agreement_id','schema_version','origin','revision','status','category'].includes(field)));
    recorded={remaining,extra};
   }else datedValue(card,row);
   for(const id of new Set([row.predecessor_id,...(Array.isArray(row.stable_term_ids)?row.stable_term_ids:[])]))if(visibleIds.has(id))datedText(card,'a','View referenced term').href='#dated-term-'+id;
   datedDetails(card,row,recorded);section.append(card);
  }out.append(section);
 }
 if(!terms.length)datedText(out,'p','No approved terms apply for these criteria. That does not prove that no agreement or obligation applies.').className='notice';
 const extra=Object.fromEntries(Object.entries(data).filter(([key])=>!['unconditional','conditional_unevaluated','conflicts','pending_supersession','unresolved_warnings','query_warnings','source_warnings','review_pending','archived','agreement_ids','draft_revisions'].includes(key)));if(Object.keys(extra).length){datedText(out,'h3','Additional query information');datedValue(out,extra);}
 datedDetails(out,data);
}
if(datedForm){
 let latestQuery=0,editGeneration=0,submittedGeneration=0,hasSubmission=false,currentController=null;
 const out=document.getElementById('dated-result');
 const status=datedText(datedForm,'p','');status.className='query-status';status.setAttribute('role','status');status.setAttribute('aria-live','polite');
 const previous=datedText(datedForm,'p','');previous.className='warning';previous.hidden=true;
 let resultsPrevious=null;
 const updatePrevious=()=>{previous.hidden=!hasSubmission||submittedGeneration===editGeneration;previous.textContent=previous.hidden?'':'Previous criteria: filters changed after submission. Submit again to check the edited criteria.';if(resultsPrevious){resultsPrevious.hidden=previous.hidden;resultsPrevious.textContent=previous.textContent;}};
 datedForm.addEventListener('input',()=>{editGeneration++;updatePrevious();});
 datedForm.addEventListener('change',()=>{editGeneration++;updatePrevious();});
 datedForm.addEventListener('submit',async event=>{
  event.preventDefault();const query=++latestQuery;currentController?.abort();const controller=new AbortController();currentController=controller;
  submittedGeneration=editGeneration;hasSubmission=true;updatePrevious();
  const params=new URLSearchParams();for(const [key,value] of new FormData(datedForm))if(['as_of','item','store','channel'].includes(key)&&String(value)!=='')params.append(key,String(value));
  const criteria=Array.from(params,([key,value])=>(key==='as_of'?'Date: '+datedDay(value):datedLabel(key)+': '+value)).join(' · ');
  out.replaceChildren();out.className='';resultsPrevious=datedText(out,'p','');resultsPrevious.className='warning';updatePrevious();datedText(out,'h2','Terms on this date').id='dated-results-heading';datedText(out,'p',criteria).className='query-criteria';status.textContent='Loading terms…';
  let timeout;try{
   // The explicit rejection also bounds fetch adapters that do not honor abort.
   const deadline=new Promise((_,reject)=>{timeout=setTimeout(()=>{controller.abort();reject(new Error('Timeout'));},30000);});
   const load=(async()=>{const response=await fetch(datedForm.dataset.endpoint+'?'+params,{signal:controller.signal});if(!response.ok)throw new Error('Request failed');return response.json();})();
   const data=await Promise.race([load,deadline]);if(query!==latestQuery)return;
   datedRender(out,data);updatePrevious();const resultsLink=document.getElementById('dated-results-link');if(resultsLink)resultsLink.hidden=false;status.textContent=(data.unconditional.length+data.conditional_unevaluated.length)+' terms; '+data.conditional_unevaluated.length+' conditional.'+(data.query_warnings.length?' Search limitations apply.':'')+(editGeneration!==submittedGeneration?' Previous criteria; submit again.':'');
  }catch(error){
   if(query!==latestQuery)return;out.replaceChildren();out.className='error';resultsPrevious=datedText(out,'p','');resultsPrevious.className='warning';updatePrevious();datedText(out,'h2','Unable to retrieve terms');datedText(out,'p','Results could not be loaded. Check your connection and submit again to retry.');datedText(out,'p',criteria);status.textContent='Unable to retrieve terms. Submit again to retry.';updatePrevious();
  }finally{clearTimeout(timeout);if(query===latestQuery)currentController=null;}
 });
 // Finance users (and anyone on a published agreement) see today's terms straight away.
 if(datedForm.dataset.autoload==='true'&&typeof datedForm.requestSubmit==='function')datedForm.requestSubmit();
}

// Direct next-step links reveal the existing metadata disclosure.
if(typeof window!=='undefined'){
 const revealAgreementDetails=()=>{const target=window.location.hash.length>1?document.getElementById(decodeURIComponent(window.location.hash.slice(1))):null;const panel=target?.tagName==='DETAILS'?target:target?.closest?.('details');if(panel){panel.open=true;panel.scrollIntoView?.({block:'start'});}};
 window.addEventListener('hashchange',revealAgreementDetails);revealAgreementDetails();
}

// Cross-agreement lookup: one supplier, one date, every agreement — reuses the dated term cards.
const supplierOut=document.getElementById('supplier-terms');
if(supplierOut?.dataset?.endpoint){
 (async()=>{
  try{
   const url=supplierOut.dataset.endpoint+'?'+new URLSearchParams({as_of:supplierOut.dataset.asOf});
   const response=await fetch(url,{credentials:'same-origin'});if(!response.ok)throw new Error('HTTP '+response.status);
   const data=await response.json();supplierOut.replaceChildren();
   datedText(supplierOut,'h2',data.supplier.name+' on '+datedDay(data.as_of));
   const total=data.agreements.reduce((n,a)=>n+a.result.unconditional.length+a.result.conditional_unevaluated.length,0);
   datedText(supplierOut,'p',total+' term'+(total===1?'':'s')+' from '+data.agreements.length+' agreement'+(data.agreements.length===1?'':'s')+'.').className='muted';
   if(total){
    const glance=document.createElement('section');glance.className='panel at-a-glance';datedText(glance,'h3','At a glance');
    const table=document.createElement('table');const head=document.createElement('tr');for(const h of ['Term','In short','Agreement','Status']){const th=document.createElement('th');th.textContent=h;head.append(th);}table.append(head);
    for(const a of data.agreements)for(const [kind,rows] of [['Approved',a.result.unconditional],['Conditional — check',a.result.conditional_unevaluated]])for(const row of rows){
     const tr=document.createElement('tr');const tv=datedObject(row.typed_value)?row.typed_value:{};
     const listed=(field,label)=>(Array.isArray(tv[field])?tv[field]:[]).map(c=>typeof c==='string'?c:JSON.stringify(c)).filter(Boolean).map(c=>label+c);
     const condition=[...listed('conditions','only if: '),...listed('exclusions','except: ')].join('; ');
     const cells=[datedCategories[row.category]||datedLabel(row.category||'Term'),(datedSummary({...tv,category:tv.category??row.category}).replace(/^In short: /,'')||tv.source_wording||'')+(condition?' — '+condition:''),a.title,kind];
     for(const [i,value] of cells.entries()){const td=document.createElement('td');if(i===0&&typeof row.stable_term_id==='string'){const link=document.createElement('a');link.href='#dated-term-'+row.stable_term_id;link.textContent=value;td.append(link);}else td.textContent=value;if(i===3&&kind!=='Approved')td.className='warning-text';tr.append(td);}
     table.append(tr);
    }
    glance.append(table);supplierOut.append(glance);
   }
   if(!data.agreements.length)datedText(supplierOut,'p','No reviewed agreements for this supplier.').className='panel empty';
   for(const a of data.agreements){
    const section=document.createElement('section');section.className='panel supplier-agreement';
    const heading=datedText(section,'h3','');const link=document.createElement('a');link.href='/agreements/'+encodeURIComponent(a.id)+'/';link.textContent=a.title;heading.append(link);
    datedRender(section,a.result);supplierOut.append(section);
   }
  }catch(error){supplierOut.replaceChildren();datedText(supplierOut,'p','Unable to retrieve terms. Try again.').className='error';}
 })();
}

// Demo AI proposals can take a minute at high reasoning effort: show progress and prevent double submits.
for(const form of document.querySelectorAll('form.ai-propose')){
 form.addEventListener('submit',()=>{const button=form.querySelector('button');if(button){button.disabled=true;button.textContent='AI is reading the contract… (usually under a minute)';}});
}

// Approved term page: a read-only view built like Finance's term card; "Change this term" opens the editor.
const approvedRoot=document.getElementById('approved-view');
if(approvedRoot&&approvedRoot.id==='approved-view'){
 const termForm=document.getElementById('term-form'),changeButton=document.getElementById('change-term');
 const dirtyBadge=document.getElementById('editor-dirty-status');if(dirtyBadge)dirtyBadge.hidden=true;  // nothing to save while read-only
 const openEditor=()=>{if(dirtyBadge)dirtyBadge.hidden=false;termForm.hidden=false;const cite=document.getElementById('cite-panel');if(cite)cite.hidden=false;approvedRoot.hidden=true;for(const id of ['change-term-bar','change-term-help']){const node=document.getElementById(id);if(node)node.hidden=true;}const type=document.getElementById('category');if(type&&typeof type.focus==='function')type.focus();};
 try{
  const env=JSON.parse(document.getElementById('initial-envelope').textContent),cfg=JSON.parse(document.getElementById('editor-config').textContent);
  const tv=datedObject(env.typed_value)?env.typed_value:{},evidence=Array.isArray(cfg.approvedEvidence)?cfg.approvedEvidence.filter(datedObject):[];
  const summary=datedSummary({...tv,category:tv.category});if(summary)datedText(approvedRoot,'p',summary).className='term-summary';
  const scope=env.scope,simple=datedObject(scope)&&['items','stores','channels'].every(k=>datedObject(scope[k])&&scope[k].kind==='all');
  datedText(approvedRoot,'p',(env.effective_from?'Valid from '+datedDay(env.effective_from):'Start not specified')+(env.effective_to?' · ends before '+datedDay(env.effective_to):' · no end date recorded')+(simple?' · all items, stores and channels':'')).className='term-meta';
  if(!simple&&scope)datedScope(approvedRoot,scope);
  for(const field of ['conditions','exclusions'])if(Array.isArray(tv[field])&&tv[field].length){datedText(approvedRoot,'h5',datedLabel(field));datedValue(approvedRoot,tv[field]);}
  datedEvidence(approvedRoot,evidence);
  const reasons=(Array.isArray(tv.unresolved_fields)?tv.unresolved_fields:[]).filter(datedObject);
  const notStated=reasons.filter(r=>r.reason!=='not_applicable'),notApplicable=reasons.filter(r=>r.reason==='not_applicable'&&!(r.path==='/effective_to'&&!env.effective_to));
  const wording=typeof tv.source_wording==='string'&&tv.source_wording.trim()&&!evidence.some(e=>e.exact_supporting_text===tv.source_wording)?tv.source_wording:null;
  datedFacts(approvedRoot,tv,evidence,{notStated,notApplicable,wording});
 }catch(_){openEditor();}  // never leave the term without a view
 changeButton?.addEventListener('click',openEditor);
}
