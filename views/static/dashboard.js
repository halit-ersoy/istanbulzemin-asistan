'use strict';
const $ = id => document.getElementById(id);
const number = value => value == null ? '—' : Number(value).toLocaleString('tr-TR');
const state = {
 documents: [],
 page: 0,
 busy: false,
 chatBusy: false,
 activeModel: '',
 thinkEnabled: false,
 deepModel: '',
 deepThinkEnabled: false,
 localModels: [],
 chatSessions: [],
 orgProfiles: [],
 activeTaskId: null,
 activeAbortController: null,
 activeSessionId: (()=>{try{return localStorage.getItem('iz_active_chat_id')||null;}catch{return null;}})(),
 modelChoice: (()=>{try{return localStorage.getItem('iz_chat_model')||'';}catch{return '';}})(),
 cloudInfo: null
};
window.addEventListener('pagehide',()=>{
 if(!state.chatBusy)return;
 if(state.activeTaskId){
  try{fetch(`/api/tasks/${encodeURIComponent(state.activeTaskId)}/cancel`,{method:'POST',keepalive:true}).catch(()=>{});}catch{}
 }
 if(state.activeAbortController){
  try{state.activeAbortController.abort('pagehide');}catch{}
 }
});
function setActiveSessionId(id){
 state.activeSessionId=id||null;
 try{
  if(state.activeSessionId)localStorage.setItem('iz_active_chat_id',state.activeSessionId);
  else localStorage.removeItem('iz_active_chat_id');
 }catch{}
}
const titles = {
 overview:['Genel bakış','Arşiv çalışma alanı','Belge kataloğu, kaynak araştırması ve analiz durumu.'],
 research:['Kaynak araştırma','Kaynak araştırma','Belge ve bölüm düzeyinde araştırma yapın; yanıtın kapsamını inceleyin.'],
 archive:['Belge arşivi','Belge arşivi','Belgelerinizi tarayın, dosya sağlığını ve indeks durumunu takip edin.'],
 jobs:['Derin analiz','Derin analiz','Kalıcı iş kuyruğunu ve yerel modelin ilerlemesini izleyin.'],
 analytics:['Veri analizi','Veri analizi','Hesaplamaları seçtiğiniz çalışma sayfası ve sütunla sınırlandırın.'],
 security:['Erişim ve gizlilik','Erişim ve gizlilik','Arşiv sınırları, yerel işleme ve bulut aktarım politikasını inceleyin.'],
 quality:['Kalite ve yedekleme','Kalite ve yedekleme','Doğrulama durumunu takip edin ve katalog yedeği oluşturun.']
};
function notice(message, error=false){$('notice').textContent=message;$('notice').className='notice'+(error?' error':'');$('notice').hidden=false;}
function formatShortTime(isoStr){
 if(!isoStr)return '';
 const d=new Date(isoStr);
 if(Number.isNaN(d.getTime()))return '';
 return d.toLocaleString('tr-TR',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'});
}
function formatModelOption(m){
 const parts=[];
 if(m.parameter_size)parts.push(m.parameter_size);
 if(m.size_gb)parts.push(`${m.size_gb} GB`);
 if(m.max_context)parts.push(`${Math.round(Number(m.max_context)/1024)}K bağlam`);
 return parts.length?`${m.name} (${parts.join(' · ')})`:m.name;
}
function formatBytesGb(bytes){
 const num=Number(bytes||0);
 if(!num||num<=0)return '0 GB';
 return `${(num/(1024**3)).toFixed(1)} GB`;
}
function syncLocalModelUI(info={}){
 if(info.research_model||info.active_model)state.activeModel=info.active_model||info.research_model;
 if(typeof info.think_enabled==='boolean')state.thinkEnabled=info.think_enabled;
 if(Array.isArray(info.local_models))state.localModels=info.local_models;
 else if(Array.isArray(info.models))state.localModels=info.models;
 const select=$('local-model-select');
 if(select){
  const list=state.localModels.length?[...state.localModels]:(state.activeModel?[{name:state.activeModel}]:[]);
  if(state.activeModel&&!list.some(m=>m.name===state.activeModel)){
   list.unshift({name:state.activeModel});
  }
  select.replaceChildren();
  list.forEach(m=>select.append(new Option(formatModelOption(m),m.name)));
  if(info.cloud_provider)state.cloudInfo=info.cloud_provider;
  if(state.cloudInfo?.ready)select.append(new Option(state.cloudInfo.model+' · Bulut','@cloud'));
  if(!list.length)select.prepend(new Option('Varsayılan yerel model',''));
  const available=Array.from(select.options).some(option=>option.value===state.modelChoice);
  select.value=state.modelChoice && available ? state.modelChoice : state.activeModel;
 }
 if($('overview-think-status'))$('overview-think-status').textContent='Göreve göre';
 syncJobsModelUI(info,false);
 if($('model-manager-dialog')?.open)renderInstalledModelsList();
}
function syncJobsModelUI(info={}, isJobsEndpoint=false){
 if(info.deep_model||(isJobsEndpoint&&info.active_model))state.deepModel=info.deep_model||info.active_model;
 else if(!state.deepModel&&state.activeModel)state.deepModel=state.activeModel;
 if(typeof info.deep_think_enabled==='boolean')state.deepThinkEnabled=info.deep_think_enabled;
 else if(isJobsEndpoint&&typeof info.think_enabled==='boolean')state.deepThinkEnabled=info.think_enabled;
 if(Array.isArray(info.local_models))state.localModels=info.local_models;
 else if(isJobsEndpoint&&Array.isArray(info.models))state.localModels=info.models;
 const select=$('jobs-model-select');
 if(select){
  const list=state.localModels.length?[...state.localModels]:(state.deepModel?[{name:state.deepModel}]:[]);
  if(state.deepModel&&!list.some(m=>m.name===state.deepModel)){
   list.unshift({name:state.deepModel});
  }
  select.replaceChildren();
  list.forEach(m=>select.append(new Option(formatModelOption(m),m.name)));
  if(state.deepModel)select.value=state.deepModel;
 }
 const locked=Boolean(info.is_running);
 if($('jobs-model-select'))$('jobs-model-select').disabled=locked;
 if($('jobs-think-toggle')){$('jobs-think-toggle').checked=Boolean(state.deepThinkEnabled);$('jobs-think-toggle').disabled=locked;}
 if($('jobs-think-label'))$('jobs-think-label').textContent=state.deepThinkEnabled?'Açık · Derin Analiz':'Kapalı · Hızlı JSON';
 if($('jobs-model-group'))$('jobs-model-group').classList.toggle('is-disabled',locked);
 if($('jobs-think-group'))$('jobs-think-group').classList.toggle('is-disabled',locked);
}
function renderInstalledModelsList(){
 const host=$('installed-models-list');
 if(!host)return;
 host.replaceChildren();
 const models=Array.isArray(state.localModels)?state.localModels:[];
 if(!models.length){
  const empty=document.createElement('p');empty.className='muted small';
  empty.textContent='Kurulu yerel sohbet modeli bulunamadı. Yukarıdaki alandan HuggingFace linki veya Ollama model adıyla indirebilirsiniz.';
  host.append(empty);
  return;
 }
 models.forEach(m=>{
  const row=document.createElement('div');row.className='installed-model-item';
  const meta=document.createElement('div');meta.className='installed-model-meta';
  const title=document.createElement('div');title.className='installed-model-title';
  const nameEl=document.createElement('strong');nameEl.textContent=m.name;
  title.append(nameEl);
  if(state.activeModel&&m.name===state.activeModel){
   const b=document.createElement('span');b.className='model-badge';b.textContent='Aktif';title.append(b);
  }
  if(state.deepModel&&m.name===state.deepModel){
   const b=document.createElement('span');b.className='model-badge is-deep';b.textContent='Derin Analiz';title.append(b);
  }
  const details=[];
  if(m.size_gb)details.push(`${m.size_gb} GB`);
  if(m.parameter_size)details.push(m.parameter_size);
  if(m.quantization)details.push(m.quantization);
  if(m.max_context)details.push(`Bağlam: ${number(m.max_context)} token`);
  const sub=document.createElement('p');sub.className='installed-model-sub';
  sub.textContent=details.join(' · ')||'Yerel model';
  meta.append(title,sub);

  const delBtn=document.createElement('button');
  delBtn.type='button';
  delBtn.className='button secondary danger-ghost model-delete-btn';
  delBtn.textContent='Kaldır (Sil)';
  delBtn.addEventListener('click',()=>deleteInstalledModel(m.name,delBtn));
  row.append(meta,delBtn);
  host.append(row);
 });
}
async function refreshLocalModelsList(){
 const data=await api('/api/models/local');
 syncLocalModelUI(data);
 renderInstalledModelsList();
 return data;
}
async function openModelManager(){
 const dlg=$('model-manager-dialog');
 if(!dlg)return;
 if(!dlg.open)dlg.showModal();
 renderInstalledModelsList();
 try{await refreshLocalModelsList();}catch(err){notice(err.message,true);}
}
function closeModelManager(){
 const dlg=$('model-manager-dialog');
 if(dlg&&dlg.open)dlg.close();
}
async function deleteInstalledModel(modelName,btnEl){
 if(!modelName)return;
 if(!window.confirm(`"${modelName}" modelini yerel depodan kalıcı olarak silmek istiyor musunuz?`))return;
 if(btnEl)btnEl.disabled=true;
 try{
  const res=await api('/api/models/local/delete',{model:modelName});
  if(state.modelChoice===modelName){
   state.modelChoice=res.active_model||'';
   try{if(state.modelChoice)localStorage.setItem('iz_chat_model',state.modelChoice);else localStorage.removeItem('iz_chat_model');}catch{}
  }
  syncLocalModelUI(res);
  renderInstalledModelsList();
  notice(res.message||`Model kaldırıldı: ${modelName}`);
 }catch(error){
  notice(error.message,true);
  if(btnEl)btnEl.disabled=false;
 }
}
let modelPullAbortController=null;
async function handleModelPullSubmit(event){
 event.preventDefault();
 const input=$('hf-model-input'),btn=$('hf-model-pull-btn'),cancelBtn=$('hf-model-pull-cancel-btn');
 const wrap=$('model-pull-progress-wrap'),bar=$('model-pull-progress'),statusEl=$('model-pull-status');
 const reference=(input?.value||'').trim();
 if(!reference||modelPullAbortController)return;
 modelPullAbortController=new AbortController();
 if(btn)btn.disabled=true;
 if(cancelBtn){cancelBtn.hidden=false;cancelBtn.disabled=false;}
 if(wrap)wrap.hidden=false;
 if(bar)bar.value=0;
 if(statusEl)statusEl.textContent='İndirme başlatılıyor…';
 try{
  let doneEvent=null,pullErr=null,pullCancelled=false;
  await streamNdjson('/api/models/local/pull/stream',{reference},ev=>{
   if(ev.type==='status'||ev.type==='progress'){
    const pct=Number(ev.percent||0);
    if(bar)bar.value=pct;
    const sizeNote=(ev.total>0)?` (${formatBytesGb(ev.completed)} / ${formatBytesGb(ev.total)})`:'';
    const rawSt=ev.status||'İndiriliyor';
    if(statusEl)statusEl.textContent=`${rawSt}… %${Math.round(pct)}${sizeNote}`;
   }else if(ev.type==='error'){
    pullErr=ev.message||'Model indirilemedi.';
    if(statusEl)statusEl.textContent=pullErr;
   }else if(ev.type==='cancelled'){
    pullCancelled=true;
    if(statusEl)statusEl.textContent=ev.message||'İndirme iptal edildi.';
   }else if(ev.type==='done'){
    doneEvent=ev;
    if(bar)bar.value=100;
    if(statusEl)statusEl.textContent=`Tamamlandı: ${ev.model||reference} (%100)`;
   }
  },{signal:modelPullAbortController.signal,firstEventTimeoutMs:60000,idleTimeoutMs:600000});
  if(pullErr)throw new Error(pullErr);
  if(pullCancelled){notice('Model indirme işlemi iptal edildi.');return;}
  if(doneEvent){
   if(input)input.value='';
   syncLocalModelUI(doneEvent);
   await refreshLocalModelsList().catch(()=>{});
   notice(doneEvent.message||`Model indirildi: ${doneEvent.model||reference}`);
  }
 }catch(error){
  if(error&&error.name==='AbortError'){
   if(statusEl)statusEl.textContent='Model indirme kullanıcı tarafından iptal edildi.';
   notice('Model indirme iptal edildi.');
  }else{
   if(statusEl)statusEl.textContent=error.message||'Model indirme hatası.';
   notice(error.message||'Model indirilemedi.',true);
  }
 }finally{
  modelPullAbortController=null;
  if(btn)btn.disabled=false;
  if(cancelBtn){cancelBtn.hidden=true;cancelBtn.disabled=false;}
 }
}
async function applyJobsModelSettings({model, thinkEnabled}){
 const body={};
 if(model!==undefined)body.model=model;
 if(thinkEnabled!==undefined)body.think_enabled=Boolean(thinkEnabled);
 try{
  const res=await api('/api/jobs/model',body);
  syncJobsModelUI(res,true);
  if($('worker-status'))$('worker-status').textContent=`${res.is_running?'Çalışıyor':'Beklemede'} · ${res.active_model||'yerel'}`;
  notice(res.message||`Derin analiz modeli güncellendi: ${res.active_model}`);
 }catch(error){
  await refreshJobs().catch(()=>{});
  notice(error.message,true);
 }
}
async function api(path, body, method){
 const resolvedMethod=method||(body===undefined?'GET':'POST');
 const init={method:resolvedMethod};
 if(body!==undefined){init.headers={'Content-Type':'application/json'};init.body=JSON.stringify(body);}
 const response=await fetch(path,init);
 let data;try{data=await response.json();}catch{throw new Error('Sunucudan geçerli bir yanıt alınamadı.');}
 if(!response.ok||data.error){const detail=data.detail||data.error||'İşlem başarısız.';throw new Error(typeof detail==='string'?detail:detail.map(x=>x.msg).join('; '));}
 return data;
}
function show(view){if(!titles[view])view='research';document.body.dataset.screen=view;document.querySelectorAll('[data-panel]').forEach(x=>x.hidden=x.dataset.panel!==view);document.querySelectorAll('[data-view]').forEach(x=>{const active=x.dataset.view===view;x.classList.toggle('active',active);if(active)x.setAttribute('aria-current','page');else x.removeAttribute('aria-current');});const [crumb,title,description]=titles[view];$('breadcrumb').textContent=crumb;$('page-title').textContent=title;$('page-description').textContent=description;location.hash=view;}
const health={healthy:'Sağlıklı',partial_ocr:'OCR gerekli',empty:'Boş',corrupted:'Bozuk',encrypted:'Şifreli',unsupported:'Desteklenmiyor',access_denied:'Erişim yok'};
const confidentiality={internal:'Kurum içi',public:'Açık',confidential:'Gizli'};
function cell(text){const td=document.createElement('td');td.textContent=text;return td;}
function docRow(doc){const row=document.createElement('tr');const name=cell('');const title=document.createElement('span');title.textContent=doc.file_name;const open=document.createElement('button');open.type='button';open.className='text-button';open.append(title);open.addEventListener('click',()=>openSource(doc.id));const symbol=document.createElement('span');symbol.className='doc-symbol';symbol.setAttribute('aria-hidden','true');symbol.textContent=String(doc.extension||doc.category||'DOC').replace('.','').toUpperCase().slice(0,4);const group=document.createElement('div');group.className='doc-name';group.append(symbol,open);name.append(group);const detail=document.createElement('small');detail.textContent=`#${doc.id} · ${doc.is_indexed?'İndeksli':'İndekslenmedi'}`;name.append(detail);name.title=doc.file_path;row.append(name,cell(String(doc.category).toUpperCase()),cell(number(Math.round(doc.size_bytes/1024))+' KB'));for(const [value,label,style] of [[doc.health_status,health[doc.health_status]||doc.health_status,doc.health_status==='healthy'?'ok':'warn'],[doc.confidentiality,confidentiality[doc.confidentiality]||doc.confidentiality,doc.confidentiality==='confidential'?'secret':'']]){const td=cell('');const badge=document.createElement('span');badge.className='badge '+style;badge.textContent=label;td.append(badge);if(value===doc.health_status)td.title=doc.status_detail||'';row.append(td);}return row;}
function renderRows(target,docs){target.replaceChildren();if(!docs.length){const row=document.createElement('tr');const td=cell('Gösterilecek belge bulunamadı.');td.colSpan=5;row.append(td);target.append(row);}else docs.forEach(d=>target.append(docRow(d)));}
function renderDocuments(){const query=$('doc-filter').value.toLocaleLowerCase('tr-TR');const docs=state.documents.filter(d=>(d.file_name||'').toLocaleLowerCase('tr-TR').includes(query)&&(!$('problem-only').checked||d.health_status!=='healthy'));const max=Math.max(0,Math.ceil(docs.length/25)-1);state.page=Math.min(state.page,max);renderRows($('all-docs'),docs.slice(state.page*25,(state.page+1)*25));renderRows($('recent-docs'),state.documents.slice(-5).reverse());$('doc-count').textContent=`${number(docs.length)} belge · Sayfa ${state.page+1} / ${max+1}`;$('prev-page').disabled=state.page===0;$('next-page').disabled=state.page>=max;}
async function refreshJobs(){const data=await api('/api/jobs/overview');syncJobsModelUI(data,true);$('completed-stat').textContent=number(data.completed_count);$('worker-status').textContent=(data.is_running?'Çalışıyor':'Beklemede')+(data.deep_model?` · ${data.deep_model}`:'');$('job-state').textContent=data.is_running?'ÇALIŞIYOR':'BEKLEMEDE';$('job-progress').value=data.progress_percent;$('job-stats').replaceChildren();for(const [label,value] of [['Bekleyen',data.pending_count],['Tamamlanan',data.completed_count],['Hatalı',data.failed_count],['İlerleme',number(data.progress_percent)+'%']]){const box=document.createElement('div');box.className='job-stat';box.textContent=label;const n=document.createElement('strong');n.textContent=typeof value==='number'?number(value):value;box.append(n);$('job-stats').append(box);}$('job-result').textContent=data.last_error||(data.analysis_complete?'Yerel anlamlandırma tamamlandı.\n':'Yerel anlamlandırma henüz tamamlanmadı. Taslak kart: '+number(data.active_card_states?.draft)+'\n')+(data.legacy_unverified_count ? `${number(data.legacy_unverified_count)} eski görev model çalıştırılmadan tamamlandı olarak kaydedilmiş. Eksik görevleri ekle ile analiz kuyruğuna alınabilir.\n\n` : '')+`Seçili model: ${data.deep_model||state.deepModel||'yerel'} · Düşünme: ${data.deep_think_enabled?'Açık':'Kapalı'}\nÖlçülen hız: ${number(data.last_speed_jobs_per_sec)} görev/sn\nTahmini kalan süre: ${data.estimated_remaining_seconds==null?'Henüz ölçülmedi':number(data.estimated_remaining_seconds)+' sn'}`;}
function updateColumnHints(){
 const tables=state.analyticsTables||[];
 const sheet=$('analysis-sheet').value.trim();
 const scoped=sheet?tables.filter(t=>t.sheet_name===sheet):tables;
 const active=scoped.length?scoped:tables;
 const cols=[];
 active.forEach(t=>(t.headers||[]).forEach(h=>{if(!cols.includes(h))cols.push(h);}));
 $('column-list').replaceChildren();
 cols.forEach(h=>{const opt=document.createElement('option');opt.value=h;$('column-list').append(opt);});
 const named=cols.filter(h=>!/^[A-Z]{1,2}$/.test(h));
 const preview=(named.length?named:cols);
 const sheets=tables.map(t=>t.sheet_name);
 $('analysis-hint').textContent=tables.length?`Sayfalar (${tables.length}): ${sheets.join(', ')} · Sütunlar: ${preview.slice(0,12).join(', ')}${preview.length>12?' …':''}`:'Bu belgede yapısal Excel hücresi bulunamadı.';
}
async function loadAnalyticsTables(docId){
 state.analyticsTables=[];
 $('sheet-list').replaceChildren();$('column-list').replaceChildren();
 if(!docId){$('analysis-hint').textContent='Excel belgesi seçildiğinde sayfa ve sütun önerileri burada görüntülenir.';return;}
 try{
  const tables=await api(`/api/analytics/tables/${docId}`);
  state.analyticsTables=tables;
  tables.forEach(t=>{const opt=document.createElement('option');opt.value=t.sheet_name;$('sheet-list').append(opt);});
  if(tables.length===1&&!$('analysis-sheet').value){$('analysis-sheet').value=tables[0].sheet_name;}
  updateColumnHints();
 }catch{ $('analysis-hint').textContent='Tablo şeması alınamadı.'; }
}
async function refresh(){if(state.busy)return;state.busy=true;$('refresh').disabled=true;try{const [status,docs]=await Promise.all([api('/api/status'),api('/api/archive/documents')]);state.documents=docs;document.querySelectorAll('[data-stat]').forEach(el=>el.textContent=number(status.catalog[el.dataset.stat]));$('ollama-status').textContent=status.ollama_online?`Bağlı (${status.research_model||'yerel'})`:'Çevrimdışı';syncLocalModelUI(status);const cp=status.cloud_provider||{};const backendNames={antigravity_cli:'Antigravity CLI',gemini_rest_api:'Gemini REST API',none:'Hazır değil'};const cpLabel=backendNames[cp.active_backend]||cp.active_backend||'Bilinmiyor';const fullUnrestricted=Boolean(status.allow_cloud_for_confidential&&status.allow_cloud_for_internal);const permScope=fullUnrestricted?'Tam yetkili (Gizlilik kısıtı yok)':(status.allow_cloud_for_confidential?'Tam izinli (Kurum içi + Gizli)':'Kurum içi izinli');$('cloud-policy-detail').textContent=fullUnrestricted?'Gizlilik kısıtlaması kapalı: Yerel ve bulut modeller arşivdeki tüm belge, tablo ve içerikleri eksiksiz işleyebilir.':status.allow_cloud_for_internal?'Kurum içi içerik için bulut aktarımı açık. Gizli belgeler ve tespit edilen kişisel veriler yerel modele yönlendirilir.':'Kurum içi ve gizli içerik için bulut aktarımı kapalı. Açık belgeler, seçtiğiniz yönteme göre bulutta işlenebilir.';$('cloud-status').textContent=status.allow_cloud_for_internal?(cp.ready?`${cpLabel} · ${permScope}`:`${permScope} · Sağlayıcı yok`):(cp.ready?`Kapalı (${cpLabel} hazır)`:'Kapalı (yalnız yerel)');if($('search-backend'))$('search-backend').textContent=status.vector_backend||'SQLite + FTS5';if($('vector-note'))$('vector-note').textContent=(status.vector_store&&status.vector_store.enabled)?`Qdrant (${status.vector_store.mode}) aktif · Embedding: ${status.embedding_model||'bilinmiyor'} (${status.embedding_ready?'hazır':'yedek hash'})`:'Qdrant devre dışı; SQLite + FTS5 kullanılıyor.';if($('qdrant-pilot-status'))$('qdrant-pilot-status').textContent=(status.vector_store&&status.vector_store.enabled)?`Qdrant (${status.vector_store.mode}) + ${status.embedding_model||'embedding'} aktif`:'Qdrant bekleniyor';if($('relations-count'))$('relations-count').textContent=number(status.catalog.total_relations);$('allowed-roots').replaceChildren();for(const path of status.allowed_roots){const li=document.createElement('li');li.textContent=path;$('allowed-roots').append(li);}const selected=$('analysis-doc').value;$('analysis-doc').replaceChildren(new Option('Belge seçin',''));docs.filter(d=>d.category==='excel').forEach(d=>$('analysis-doc').append(new Option(`${d.file_name} (#${d.id})`,String(d.id))));$('analysis-doc').value=selected;if($('analysis-doc').value)await loadAnalyticsTables($('analysis-doc').value);renderDocuments();await refreshJobs();$('connection').textContent='Sistem bağlı';$('connection').dataset.state='connected';$('updated-at').textContent='Son güncelleme '+new Date().toLocaleTimeString('tr-TR',{hour:'2-digit',minute:'2-digit'});}catch(error){$('connection').textContent='Bağlantı hatası';$('connection').dataset.state='error';notice(error.message,true);}finally{state.busy=false;$('refresh').disabled=false;}}
function renderSources(sources){$('studio-sources').hidden=!sources.length;$('source-count').textContent=String(sources.length);$('sources').replaceChildren();if(!sources.length){$('sources').textContent='Bu yanıt için kaynak bulunamadı.';return;}sources.forEach((s,i)=>{const item=document.createElement('div');item.className='source-item';const title=document.createElement('strong');const kind=s.source_type==='web'?'[Web] ':'[Arşiv] ';title.textContent=`${i+1}. ${kind}${s.file_name||s.title||'Kaynak'}`;const location=document.createElement('p');location.textContent=[s.page_number?`Sayfa ${s.page_number}`:'',s.section_title||s.title||'',s.cell_address?`Hücre ${s.cell_address}`:'',s.chunk_index!=null?`Parça ${s.chunk_index}`:'',s.version_id!=null?`Sürüm #${s.version_id}`:'',s.sha256?`SHA ${String(s.sha256).slice(0,8)}`:''].filter(Boolean).join(' · ')||'Konum bilgisi verilmedi';const path=document.createElement('p');path.textContent=s.file_path||s.url||'';item.append(title,location,path);if(s.doc_id){const open=document.createElement('button');open.type='button';open.className='text-button';open.textContent='Kaynağı incele ↗';open.addEventListener('click',()=>openSource(s.doc_id,s.version_id!=null?s.version_id:null));item.append(open);}else if(s.url&&/^https?:\/\//i.test(s.url)){const link=document.createElement('a');link.className='text-button';link.href=s.url;link.target='_blank';link.rel='noopener noreferrer';link.textContent='Web sayfasını aç ↗';item.append(link);}$('sources').append(item);});}
async function streamNdjson(path,body,onEvent,{signal=null,firstEventTimeoutMs=45000,idleTimeoutMs=240000}={}){
 const internalController=new AbortController();
 let abortReason='';
 const forwardAbort=()=>{abortReason='cancelled';try{internalController.abort('cancelled');}catch{}};
 if(signal){
  if(signal.aborted){const err=new Error('İstek kullanıcı tarafından durduruldu.');err.name='AbortError';throw err;}
  signal.addEventListener('abort',forwardAbort,{once:true});
 }
 let timerId=null,sawFirstEvent=false;
 const armTimer=(ms,reason)=>{
  if(timerId)clearTimeout(timerId);
  if(ms>0){timerId=setTimeout(()=>{abortReason=reason;try{internalController.abort(reason);}catch{}},ms);}
 };
 armTimer(firstEventTimeoutMs,'first_event_timeout');
 let reader=null;
 try{
  const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:internalController.signal});
  if(!response.ok){let msg='Akış başlatılamadı.';try{const d=await response.json();msg=d.detail||d.error||msg;}catch{}throw new Error(msg);}
  if(!response.body){
   const text=await response.text();
   for(const line of text.split('\n')){
    const s=line.trim();if(!s)continue;
    let parsed;try{parsed=JSON.parse(s);}catch{continue;}
    sawFirstEvent=true;onEvent(parsed);
   }
   return;
  }
  reader=response.body.getReader();
  const decoder=new TextDecoder('utf-8');
  let buf='';
  const dispatchLine=s=>{
   let parsed;
   try{parsed=JSON.parse(s);}catch{return;}
   if(!sawFirstEvent){sawFirstEvent=true;armTimer(idleTimeoutMs,'idle_timeout');}
   onEvent(parsed);
  };
  while(true){
   armTimer(sawFirstEvent?idleTimeoutMs:firstEventTimeoutMs,sawFirstEvent?'idle_timeout':'first_event_timeout');
   const {value,done}=await reader.read();
   if(value){buf+=decoder.decode(value,{stream:true});}
   const lines=buf.split('\n');buf=lines.pop()||'';
   for(const line of lines){const s=line.trim();if(s)dispatchLine(s);}
   if(done)break;
  }
  if(buf.trim())dispatchLine(buf.trim());
 }catch(err){
  if(abortReason==='cancelled'||(signal&&signal.aborted)){
   const cErr=new Error('Görev kullanıcı tarafından durduruldu.');
   cErr.name='AbortError';
   throw cErr;
  }
  if(abortReason==='first_event_timeout'){
   throw new Error('Sunucudan akış yanıtı zamanında başlamadı. Lütfen tekrar deneyin veya yeni sohbet açın.');
  }
  if(abortReason==='idle_timeout'){
   throw new Error('Sunucudan uzun süre yeni veri alınamadı (akış zaman aşımı).');
  }
  throw err;
 }finally{
  if(timerId)clearTimeout(timerId);
  if(signal)signal.removeEventListener('abort',forwardAbort);
  if(reader){try{await reader.cancel();}catch{}}
 }
}
function buildPdfBanner(fileObj){
 const box=document.createElement('div');box.className='pdf-banner';
 const msg=document.createElement('span');
 const fname=fileObj.file_name||'dosya';
 msg.textContent=fileObj.desktop_path?`Dosya hazır ve masaüstüne kaydedildi: ${fileObj.desktop_path}`:`Dosya hazırlandı: ${fname}`;
 const link=document.createElement('a');link.href=fileObj.download_url;link.download=fname;link.textContent=`${fname} İndir ↓`;
 box.append(msg,link);return box;
}
function buildDetailsBlock(titleText,items,isPre=false){
 const det=document.createElement('details');det.className='answer-details';
 const sum=document.createElement('summary');sum.textContent=titleText;det.append(sum);
 if(isPre){const pre=document.createElement('pre');pre.textContent=items;det.append(pre);}
 else{const ul=document.createElement('ul');items.forEach(t=>{const li=document.createElement('li');li.textContent=t;ul.append(li);});det.append(ul);}
 return det;
}
function makeIdempotencyKey(){
 if(typeof crypto!=='undefined'&&crypto.randomUUID)return crypto.randomUUID();
 return 'idem_'+Date.now().toString(36)+'_'+Math.random().toString(36).slice(2,10);
}
function appendOfficialDocFollowupTurn(renderOpts){
 const thread=$('chat-thread'),ans=$('answer');
 if(!thread)return;
 const prevTurn=ans?ans.querySelector('.chat-turn.assistant'):null;
 if(prevTurn&&ans)thread.insertBefore(prevTurn,ans);
 const box=document.createElement('div');
 box.className='chat-turn assistant';
 renderCompletedAnswer({...renderOpts,target:box});
 if(ans&&ans.parentNode===thread)thread.insertBefore(box,ans);
 else thread.append(box);
 box.scrollIntoView({block:'nearest'});
}
function parseSourceOptionMeta(opt){
 const rawLabel=String((opt&&opt.label)||'').trim();
 let fileName=String((opt&&opt.file_name)||'').trim();
 let locationLabel=String((opt&&opt.location_label)||'').trim();
 let versionLabel='';
 if(opt&&opt.version_number!=null)versionLabel=`v${opt.version_number}`;
 if(opt&&opt.date_short)versionLabel=versionLabel?`${versionLabel} · ${opt.date_short}`:String(opt.date_short);
 let maskedTc=String((opt&&opt.masked_tc)||'').trim();
 if(!fileName){
  const m=rawLabel.match(/^(.+?)\s*\(([^)]+)\)\s*$/);
  if(m){
   fileName=m[1].trim();
   const parts=m[2].split('·').map(p=>p.trim()).filter(Boolean);
   const verParts=[];
   parts.forEach(p=>{
    if(/^\*+\d{4}$/.test(p)||/^\d{11}$/.test(p)){if(!maskedTc)maskedTc=p;}
    else if(/^v\d+$/i.test(p)||/^\d{2}\.\d{2}\.\d{4}$/.test(p)){verParts.push(p);}
    else{locationLabel=locationLabel?`${locationLabel} · ${p}`:p;}
   });
   if(!versionLabel&&verParts.length)versionLabel=verParts.join(' · ');
  }else{
   fileName=rawLabel||String((opt&&opt.option_id)||'Kaynak');
  }
 }
 return {
  fileName,
  locationLabel:locationLabel||'Sayfa 1',
  versionLabel:versionLabel||'v1',
  maskedTc,
  docId:opt&&opt.doc_id!=null?Number(opt.doc_id):null,
  versionId:opt&&opt.version_id!=null?Number(opt.version_id):null,
  searchText:`${fileName} ${locationLabel} ${versionLabel} ${maskedTc} ${rawLabel}`.toLocaleLowerCase('tr-TR')
 };
}
function buildQuestionFallbackCard({documentId=null,sessionId=null,reason=''}){
 const sec=document.createElement('section');
 sec.className='question-card is-error-fallback';
 sec.setAttribute('role','alert');
 const head=document.createElement('div');head.className='question-card-head';
 const title=document.createElement('strong');title.className='question-card-title';
 title.textContent='Seçenekler yüklenemedi — yeniden yükle';
 const badge=document.createElement('span');badge.className='question-card-badge is-warn';
 badge.textContent='Yükleme Hatası';
 head.append(title,badge);
 sec.append(head);
 const msg=document.createElement('p');msg.className='question-card-prompt';
 msg.textContent=reason||'Bekleyen sorunun seçim seçenekleri ekrana çizilemedi. Seçenekleri sunucudan yeniden yükleyebilirsiniz.';
 sec.append(msg);
 const errBox=document.createElement('div');errBox.className='question-card-error';errBox.hidden=true;
 const actions=document.createElement('div');actions.className='question-card-footer';
 const reloadBtn=document.createElement('button');
 reloadBtn.type='button';
 reloadBtn.className='button primary-cta question-reload-btn';
 reloadBtn.textContent='Seçenekleri yeniden yükle';
 reloadBtn.addEventListener('click',async()=>{
  reloadBtn.disabled=true;
  reloadBtn.textContent='Yeniden yükleniyor…';
  errBox.hidden=true;
  try{
   let restoredCards=[];
   if(documentId){
    const doc=await api(`/api/official-documents/${encodeURIComponent(documentId)}`);
    const qs=Array.isArray(doc&&doc.questions)?doc.questions:[];
    const pending=qs.filter(q=>q&&String(q.status||'pending').toLowerCase()!=='answered');
    restoredCards=pending.length?pending:(qs.length?[qs[qs.length-1]]:[]);
   }
   if(!restoredCards.length&&sessionId){
    const sess=await api(`/api/chats/${encodeURIComponent(sessionId)}`);
    const msgs=Array.isArray(sess&&sess.messages)?sess.messages:[];
    for(let i=msgs.length-1;i>=0;i--){
     const ic=msgs[i]&&Array.isArray(msgs[i].interactive_cards)?msgs[i].interactive_cards:[];
     if(ic.length){restoredCards=ic;break;}
    }
   }
   const validCards=restoredCards.filter(c=>c&&c.question_id&&c.document_id);
   if(!validCards.length)throw new Error('Sunucuda bekleyen seçim kartı bulunamadı.');
   const holder=document.createElement('div');holder.className='question-cards-holder';
   validCards.forEach(c=>holder.append(buildQuestionCard(c)));
   sec.replaceWith(holder);
  }catch(err){
   errBox.textContent=(err&&err.message)?err.message:'Seçenekler yeniden yüklenemedi.';
   errBox.hidden=false;
   reloadBtn.disabled=false;
   reloadBtn.textContent='Seçenekleri yeniden yükle';
  }
 });
 actions.append(reloadBtn);
 sec.append(actions,errBox);
 return sec;
}
function buildQuestionCard(card){
 if(!card||!card.question_id||!card.document_id){
  throw new Error('Eksik soru kartı verisi.');
 }
 const sec=document.createElement('section');
 const isAnswered=String(card.status||'pending').toLowerCase()==='answered';
 const opts=Array.isArray(card.options)?card.options.filter(Boolean):[];
 const isSourceSelectionCard=
  card.field_id==='tc_source_conflict'||
  opts.some(o=>o&&(o.kind==='source'||String(o.option_id||'').startsWith('tc_src:')));

 sec.className='question-card'+(isAnswered?' is-answered':'')+(isSourceSelectionCard?' is-source-selection':'');
 sec.dataset.questionId=String(card.question_id||'');
 sec.dataset.documentId=String(card.document_id||'');
 sec.dataset.fieldId=String(card.field_id||'');

 const head=document.createElement('div');head.className='question-card-head';
 const title=document.createElement('strong');title.className='question-card-title';
 title.textContent=isSourceSelectionCard
  ?(card.selection_title||'Bu belge için hangi kaynağı kullanalım?')
  :(card.field_label||'Eksik Bilgi');
 const badge=document.createElement('span');badge.className='question-card-badge';
 badge.textContent=isAnswered?'Yanıtlandı':'Yanıt Bekleniyor';
 head.append(title,badge);
 sec.append(head);

 const promptP=document.createElement('p');promptP.className='question-card-prompt';
 promptP.textContent=card.prompt||'Lütfen eksik bilgiyi tamamlayın.';
 sec.append(promptP);

 if(isAnswered){
  const ansBox=document.createElement('div');ansBox.className='question-card-answered';
  ansBox.textContent=`Kayıtlı yanıt: ${card.display_answer||'Tamamlandı'}`;
  sec.append(ansBox);
  return sec;
 }

 const errBox=document.createElement('div');
 errBox.className='question-card-error';
 errBox.setAttribute('role','alert');
 errBox.hidden=true;

 let submitting=false;
 const controls=[];
 const setDisabled=flag=>{controls.forEach(el=>{if(el)el.disabled=flag;});};

 const submitAnswer=async({selectedOptionId=null,freeText=null,action=null})=>{
  if(submitting)return;
  submitting=true;
  setDisabled(true);
  errBox.hidden=true;
  errBox.textContent='';
  const idemKey=makeIdempotencyKey();
  try{
   const url=`/api/official-documents/${encodeURIComponent(card.document_id)}/questions/${encodeURIComponent(card.question_id)}/answer`;
   const response=await fetch(url,{
    method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({
     selected_option_id:selectedOptionId,
     free_text:freeText,
     action:action,
     idempotency_key:idemKey
    })
   });
   let data;
   try{data=await response.json();}catch{throw new Error('Sunucudan geçerli bir yanıt alınamadı.');}
   if(data&&data.valid===false){
    errBox.textContent=data.error||data.detail||'Geçersiz değer girdiniz; lütfen kontrol edip tekrar deneyin.';
    errBox.hidden=false;
    submitting=false;
    setDisabled(false);
    const inp=sec.querySelector('.question-tc-input:not([hidden]), .question-card-input');
    if(inp&&!inp.closest('[hidden]'))inp.focus();
    return;
   }
   if(!response.ok){
    throw new Error((data&&(data.detail||data.error))||'Yanıt kaydedilemedi.');
   }
   if(data.answered_card){
    const lockedCard=buildQuestionCard(data.answered_card);
    sec.replaceWith(lockedCard);
   }
   if(!data.idempotent_replay){
    if(data.next_card){
     const nextMsg=data.next_message||{};
     const isGeneralPdf=(data.next_card.card_type==='general_pdf_question')||(nextMsg.provider_used==='general_pdf_workflow');
     const wfProvider=nextMsg.provider_used||(isGeneralPdf?'general_pdf_workflow':'official_document_workflow');
     const defaultMeta=isGeneralPdf?'Belge Hazırlama Asistanı · Tercih Bekleniyor':'Resmî Belge Asistanı · Ek Bilgi Bekleniyor';
     appendOfficialDocFollowupTurn({
      question:card.prompt||'Belge hazırlama',
      answer:nextMsg.content||data.next_card.prompt||'Devam etmek için aşağıdaki bilgiyi tamamlayın.',
      meta:nextMsg.meta||defaultMeta,
      providerUsed:wfProvider,
      sources:Array.isArray(nextMsg.citations)?nextMsg.citations:[],
      notes:[],
      status:'needs_clarification',
      coverage:nextMsg.coverage||{knowledge_type:'general',provider_used:wfProvider,task_id:data.task_id,document_id:card.document_id},
      warnings:Array.isArray(nextMsg.warnings)?nextMsg.warnings:[],
      interactiveCards:[data.next_card],
      createdAt:nextMsg.created_at||new Date().toISOString(),
      updateSources:false
     });
    }else if(data.completed&&data.payload){
     const p=data.payload;
     const wfProvider=p.provider_used||(card.card_type==='general_pdf_question'?'general_pdf_workflow':'official_document_workflow');
     const doneMeta=(wfProvider==='general_pdf_workflow')
      ?'Belge Hazırlama Asistanı · PDF Hazır'
      :(wfProvider==='bulk_research_pipeline'
       ?(p.status==='partial'?'Kanıtlı Toplu Araştırma · Kısmi':'Kanıtlı Toplu Araştırma · Excel Hazır')
       :(wfProvider==='validation_conflict_resolution'?'Çakışma Tercihi Kaydedildi':'Resmî Belge Asistanı · PDF Hazır'));
     appendOfficialDocFollowupTurn({
      question:p.question||'Belge hazırlama',
      answer:p.answer_text||'Belge PDF olarak hazırlandı.',
      meta:doneMeta,
      providerUsed:wfProvider,
      sources:Array.isArray(p.citations)?p.citations:[],
      notes:Array.isArray(p.security_notes)?p.security_notes:[],
      pdfExport:data.pdf_export||p.pdf_export||null,
      fileExports:Array.isArray(p.file_exports)?p.file_exports:(data.pdf_export?[data.pdf_export]:[]),
      status:p.status||'completed',
      coverage:p.coverage||{knowledge_type:'general',provider_used:wfProvider,task_id:data.task_id,document_id:card.document_id},
      warnings:Array.isArray(p.warnings)?p.warnings:[],
      interactiveCards:[],
      createdAt:new Date().toISOString(),
      updateSources:true
     });
     const immediateTitle=data.session_title||p.session_title||'';
     if(immediateTitle&&$('active-chat-title'))$('active-chat-title').textContent=immediateTitle;
     await loadChatSessions().catch(()=>{});
     const activeMeta=state.chatSessions.find(s=>s.id===state.activeSessionId);
     if(activeMeta)updateChatHeader(activeMeta);
     scheduleAsyncTitleSync(state.activeSessionId);
    }
   }
  }catch(err){
   errBox.textContent=(err&&err.message)?err.message:'Yanıt gönderilirken hata oluştu.';
   errBox.hidden=false;
   submitting=false;
   setDisabled(false);
  }
 };

 // --- 1. Kaynak Seçimi Kartı (çelişen T.C. kaynakları vb.) ---
 if(isSourceSelectionCard){
  const radioName=`qsrc_${card.question_id}`;
  const sourceOpts=opts.filter(o=>o.kind==='source'||String(o.option_id||'').startsWith('tc_src:'));
  const manualOpt=opts.find(o=>o.option_id==='manual_tc'||o.action==='manual_entry')||{option_id:'manual_tc',label:'Numarayı kendim gireceğim',action:'manual_entry'};
  const blankOpt=opts.find(o=>o.option_id==='leave_blank'||o.action==='leave_blank')||{option_id:'leave_blank',label:'PDF’de boş bırak',action:'leave_blank'};

  let selectedValue='';
  let expanded=sourceOpts.length<=5;
  let searchQuery='';
  const COLLAPSE_LIMIT=5;
  const rowEntries=[];

  const formWrap=document.createElement('div');
  formWrap.className='question-source-picker';
  formWrap.setAttribute('role','radiogroup');
  formWrap.setAttribute('aria-label',title.textContent);

  let searchInput=null,countBadge=null,toggleBtn=null;
  if(sourceOpts.length>COLLAPSE_LIMIT){
   const tools=document.createElement('div');tools.className='question-source-tools';
   searchInput=document.createElement('input');
   searchInput.type='search';
   searchInput.className='question-source-search';
   searchInput.placeholder='Kaynaklarda ara (dosya adı, sayfa, sürüm, son 4 hane)…';
   searchInput.setAttribute('aria-label','Kaynak adaylarında ara');
   countBadge=document.createElement('span');countBadge.className='question-source-count';
   countBadge.textContent=`${sourceOpts.length} aday kaynak`;
   tools.append(searchInput,countBadge);
   controls.push(searchInput);
   formWrap.append(tools);
  }

  const listBox=document.createElement('div');
  listBox.className='question-source-list'+(sourceOpts.length>COLLAPSE_LIMIT?' is-scrollable':'');
  const emptyFilterNote=document.createElement('p');
  emptyFilterNote.className='muted small question-source-empty';
  emptyFilterNote.textContent='Aramayla eşleşen kaynak bulunamadı.';
  emptyFilterNote.hidden=true;

  const manualBox=document.createElement('div');
  manualBox.className='question-manual-box';
  manualBox.hidden=true;
  const manualInput=document.createElement('input');
  manualInput.type='password';
  manualInput.className='question-card-input question-tc-input';
  manualInput.inputMode='numeric';
  manualInput.maxLength=11;
  manualInput.autocomplete='off';
  manualInput.placeholder='11 haneli T.C. kimlik numarasını yazın';
  manualInput.setAttribute('aria-label','11 haneli T.C. kimlik numarası');
  const toggleMaskBtn=document.createElement('button');
  toggleMaskBtn.type='button';
  toggleMaskBtn.className='button secondary question-mask-toggle';
  toggleMaskBtn.textContent='Göster';
  toggleMaskBtn.addEventListener('click',()=>{
   const showing=manualInput.type==='text';
   manualInput.type=showing?'password':'text';
   toggleMaskBtn.textContent=showing?'Göster':'Gizle';
   manualInput.focus();
  });
  manualBox.append(manualInput,toggleMaskBtn);
  controls.push(manualInput,toggleMaskBtn);

  const altRows=[];
  const updateSelectionUI=({focusManual=false}={})=>{
   rowEntries.forEach(entry=>{
    const active=entry.optionId===selectedValue;
    entry.radio.checked=active;
    entry.row.classList.toggle('is-selected',active);
   });
   altRows.forEach(entry=>{
    const active=entry.optionId===selectedValue;
    entry.radio.checked=active;
    entry.row.classList.toggle('is-selected',active);
   });
   const isManual=selectedValue===manualOpt.option_id;
   manualBox.hidden=!isManual;
   errBox.hidden=true;
   errBox.textContent='';
   if(isManual&&focusManual){
    requestAnimationFrame(()=>{try{manualInput.focus();}catch{}});
   }
  };

  const applyListVisibility=()=>{
   const q=searchQuery.toLocaleLowerCase('tr-TR').trim();
   let matched=0,shown=0;
   rowEntries.forEach(entry=>{
    const matches=!q||entry.meta.searchText.includes(q);
    if(!matches){entry.row.hidden=true;return;}
    matched++;
    const keepVisible=Boolean(q)||expanded||matched<=COLLAPSE_LIMIT||entry.optionId===selectedValue;
    entry.row.hidden=!keepVisible;
    if(keepVisible)shown++;
   });
   emptyFilterNote.hidden=matched>0;
   if(countBadge){
    countBadge.textContent=q?`${matched} / ${sourceOpts.length} eşleşti`:`${sourceOpts.length} aday kaynak`;
   }
   if(toggleBtn){
    if(q||sourceOpts.length<=COLLAPSE_LIMIT){
     toggleBtn.hidden=true;
    }else{
     toggleBtn.hidden=false;
     const hiddenCount=Math.max(0,matched-shown);
     toggleBtn.textContent=expanded?'Listeyi daralt':`Diğer ${hiddenCount} kaynağı göster`;
    }
   }
  };

  const selectChoice=(optId,{focusManual=false,scrollToCard=false}={})=>{
   selectedValue=String(optId||'');
   if(searchQuery&&rowEntries.some(e=>e.optionId===selectedValue&&e.row.hidden)){
    searchQuery='';
    if(searchInput)searchInput.value='';
   }
   if(!expanded&&rowEntries.some(e=>e.optionId===selectedValue&&e.row.hidden)){
    expanded=true;
   }
   updateSelectionUI({focusManual});
   applyListVisibility();
   if(scrollToCard){
    const targetRow=rowEntries.find(e=>e.optionId===selectedValue)?.row||sec;
    try{sec.scrollIntoView({behavior:'smooth',block:'nearest'});}catch{}
    try{targetRow.scrollIntoView({block:'nearest'});}catch{}
   }
  };

  sourceOpts.forEach((opt,idx)=>{
   const meta=parseSourceOptionMeta(opt);
   const row=document.createElement('div');
   row.className='question-source-row';
   row.dataset.optionId=opt.option_id;

   const selectArea=document.createElement('label');
   selectArea.className='question-source-select';
   const radioId=`${radioName}_opt_${idx}`;
   selectArea.htmlFor=radioId;

   const radio=document.createElement('input');
   radio.type='radio';
   radio.id=radioId;
   radio.name=radioName;
   radio.value=opt.option_id;
   radio.className='question-radio';
   radio.addEventListener('change',()=>{
    if(radio.checked)selectChoice(opt.option_id);
   });

   const body=document.createElement('span');body.className='question-source-body';
   const fnameEl=document.createElement('span');fnameEl.className='qsrc-filename';
   fnameEl.textContent=meta.fileName;
   const metaRow=document.createElement('span');metaRow.className='qsrc-meta';
   const chips=[
    {cls:'qsrc-chip',txt:meta.locationLabel},
    {cls:'qsrc-chip',txt:meta.versionLabel},
    meta.maskedTc?{cls:'qsrc-chip is-tc',txt:meta.maskedTc}:null
   ].filter(Boolean);
   chips.forEach(ch=>{
    const sp=document.createElement('span');sp.className=ch.cls;sp.textContent=ch.txt;
    metaRow.append(sp);
   });
   body.append(fnameEl,metaRow);
   selectArea.append(radio,body);

   const inspectBtn=document.createElement('button');
   inspectBtn.type='button';
   inspectBtn.className='button secondary question-inspect-btn';
   inspectBtn.textContent='İncele';
   if(meta.docId!=null){
    inspectBtn.addEventListener('click',e=>{
     e.preventDefault();
     e.stopPropagation();
     openSource(meta.docId,meta.versionId,{
      documentId:card.document_id,
      questionId:card.question_id,
      optionId:opt.option_id,
      label:`İncelenen aday kaynak: ${meta.fileName} (${meta.locationLabel} · ${meta.versionLabel}${meta.maskedTc?' · '+meta.maskedTc:''})`,
      onSelect:()=>selectChoice(opt.option_id,{scrollToCard:true})
     });
    });
   }else{
    inspectBtn.disabled=true;
    inspectBtn.title='Bu kaynak için arşiv belge bağlantısı bulunamadı.';
   }

   row.append(selectArea,inspectBtn);
   controls.push(radio,inspectBtn);
   rowEntries.push({optionId:opt.option_id,row,radio,meta});
   listBox.append(row);
  });

  listBox.append(emptyFilterNote);
  formWrap.append(listBox);

  if(sourceOpts.length>COLLAPSE_LIMIT){
   toggleBtn=document.createElement('button');
   toggleBtn.type='button';
   toggleBtn.className='text-button question-source-toggle';
   toggleBtn.addEventListener('click',()=>{
    expanded=!expanded;
    applyListVisibility();
   });
   controls.push(toggleBtn);
   formWrap.append(toggleBtn);
  }
  if(searchInput){
   searchInput.addEventListener('input',()=>{
    searchQuery=searchInput.value||'';
    applyListVisibility();
   });
  }
  applyListVisibility();

  // Alternatifler (her zaman görünür, kaydırılabilir listenin dışında!)
  const altSection=document.createElement('div');
  altSection.className='question-alternatives';

  const makeAltRow=(opt,displayLabel,extraEl=null)=>{
   const wrap=document.createElement('div');
   wrap.className='question-alt-row';
   wrap.dataset.optionId=opt.option_id;
   const lbl=document.createElement('label');
   lbl.className='question-alt-label';
   const radio=document.createElement('input');
   radio.type='radio';
   radio.name=radioName;
   radio.value=opt.option_id;
   radio.className='question-radio';
   radio.addEventListener('change',()=>{
    if(radio.checked)selectChoice(opt.option_id,{focusManual:opt.option_id===manualOpt.option_id});
   });
   const txt=document.createElement('span');
   txt.textContent=displayLabel;
   lbl.append(radio,txt);
   wrap.append(lbl);
   if(extraEl)wrap.append(extraEl);
   controls.push(radio);
   altRows.push({optionId:opt.option_id,row:wrap,radio});
   return wrap;
  };

  altSection.append(
   makeAltRow(manualOpt,'Numarayı kendim gireceğim',manualBox),
   makeAltRow(blankOpt,'PDF’de boş bırak')
  );
  formWrap.append(altSection);

  // Tek, belirgin gönderme düğmesi
  const footer=document.createElement('div');
  footer.className='question-card-footer';
  const saveBtn=document.createElement('button');
  saveBtn.type='button';
  saveBtn.className='button primary-cta question-save-btn';
  saveBtn.textContent='Yanıtı kaydet ve devam et';

  const triggerSave=()=>{
   if(submitting)return;
   if(!selectedValue){
    errBox.textContent='Lütfen yukarıdaki kaynaklardan veya alternatiflerden birini seçin.';
    errBox.hidden=false;
    return;
   }
   if(selectedValue===manualOpt.option_id){
    const rawVal=manualInput.value.trim();
    if(!rawVal){
     errBox.textContent='Lütfen geçerli 11 haneli T.C. kimlik numarasını girin.';
     errBox.hidden=false;
     manualInput.focus();
     return;
    }
    submitAnswer({selectedOptionId:manualOpt.option_id,freeText:rawVal,action:'manual_entry'});
    return;
   }
   if(selectedValue===blankOpt.option_id){
    submitAnswer({selectedOptionId:blankOpt.option_id,action:'leave_blank'});
    return;
   }
   submitAnswer({selectedOptionId:selectedValue,action:'select'});
  };

  saveBtn.addEventListener('click',triggerSave);
  manualInput.addEventListener('keydown',e=>{
   if(e.key==='Enter'){e.preventDefault();triggerSave();}
  });
  controls.push(saveBtn);
  footer.append(saveBtn);
  formWrap.append(footer);

  sec.append(formWrap,errBox);
  return sec;
 }

 // --- 2. Diğer Soru Kartları (T.C. girişi, firma/yetkili, genel PDF tercihleri vb.) ---
 let freeInput=null;
 if(opts.length){
  const optWrap=document.createElement('div');optWrap.className='question-card-options';
  opts.forEach(opt=>{
   const btn=document.createElement('button');
   btn.type='button';
   btn.className='question-option-btn'+(opt.variant==='secondary'?' is-secondary':'');
   btn.textContent=opt.option_id==='leave_blank'?'PDF’de boş bırak':(opt.label||opt.option_id||'Seç');
   btn.addEventListener('click',()=>{
    const act=opt.action||'select';
    const typed=freeInput?freeInput.value.trim():'';
    submitAnswer({
     selectedOptionId:opt.option_id||null,
     freeText:(act==='manual_entry'&&typed)?typed:null,
     action:act
    });
   });
   controls.push(btn);
   optWrap.append(btn);
  });
  sec.append(optWrap);
 }

 if(card.allow_free_text!==false){
  const form=document.createElement('form');form.className='question-card-form';
  const input=document.createElement('input');
  freeInput=input;
  const isTcInput=card.field_id==='tc_kimlik_no';
  input.type=isTcInput?'password':'text';
  input.className='question-card-input'+(isTcInput?' question-tc-input':'');
  input.autocomplete='off';
  input.placeholder=card.free_text_placeholder||'Yanıtınızı doğrudan yazın…';
  if(isTcInput){
   input.inputMode='numeric';
   input.maxLength=11;
  }
  form.append(input);
  if(isTcInput){
   const maskBtn=document.createElement('button');
   maskBtn.type='button';
   maskBtn.className='button secondary question-mask-toggle';
   maskBtn.textContent='Göster';
   maskBtn.addEventListener('click',()=>{
    const showing=input.type==='text';
    input.type=showing?'password':'text';
    maskBtn.textContent=showing?'Göster':'Gizle';
    input.focus();
   });
   controls.push(maskBtn);
   form.append(maskBtn);
  }
  const submitBtn=document.createElement('button');
  submitBtn.type='submit';
  submitBtn.className='button primary-cta question-submit-btn';
  submitBtn.textContent='Yanıtı kaydet ve devam et';
  form.addEventListener('submit',e=>{
   e.preventDefault();
   submitAnswer({freeText:input.value.trim(),action:'free_text'});
  });
  controls.push(input,submitBtn);
  form.append(submitBtn);
  sec.append(form);
 }

 sec.append(errBox);
 return sec;
}
function resetOrgProfileForm(){
 if($('org-profile-id'))$('org-profile-id').value='';
 if($('org-legal-name'))$('org-legal-name').value='';
 if($('org-address'))$('org-address').value='';
 if($('org-signatory-name'))$('org-signatory-name').value='';
 if($('org-signatory-title'))$('org-signatory-title').value='';
 if($('org-require-tc'))$('org-require-tc').checked=false;
 if($('org-is-default'))$('org-is-default').checked=false;
 if($('org-profile-save-btn'))$('org-profile-save-btn').textContent='Profili kaydet';
 if($('org-profile-cancel-btn'))$('org-profile-cancel-btn').hidden=true;
}
function renderOrgProfiles(){
 const host=$('org-profiles-list');
 if(!host)return;
 host.replaceChildren();
 const list=Array.isArray(state.orgProfiles)?state.orgProfiles:[];
 if(!list.length){
  const p=document.createElement('p');p.className='muted small';
  p.textContent='Henüz kayıtlı kurum profili yok. Resmî belgelerde kullanılacak firma bilgilerini aşağıdan ekleyebilirsiniz.';
  host.append(p);
  return;
 }
 list.forEach(p=>{
  const item=document.createElement('div');item.className='org-profile-item';
  const meta=document.createElement('div');meta.className='org-profile-meta';
  const title=document.createElement('strong');
  title.textContent=p.legal_name+(p.is_default?' · Varsayılan':'');
  meta.append(title);
  const parts=[];
  if(p.signatory_name||p.signatory_title)parts.push(`Yetkili: ${[p.signatory_name,p.signatory_title].filter(Boolean).join(' · ')}`);
  if(p.address)parts.push(`Adres: ${p.address}`);
  parts.push(p.require_tc_kimlik?'T.C. Kimlik No: Gerekli':'T.C. Kimlik No: Yalnızca istenirse');
  const sub=document.createElement('p');sub.textContent=parts.join(' · ');
  meta.append(sub);
  const acts=document.createElement('div');acts.className='org-profile-actions';
  const editBtn=document.createElement('button');editBtn.type='button';editBtn.className='button secondary';editBtn.textContent='Düzenle';
  editBtn.addEventListener('click',()=>{
   if($('org-profile-id'))$('org-profile-id').value=String(p.id);
   if($('org-legal-name'))$('org-legal-name').value=p.legal_name||'';
   if($('org-address'))$('org-address').value=p.address||'';
   if($('org-signatory-name'))$('org-signatory-name').value=p.signatory_name||'';
   if($('org-signatory-title'))$('org-signatory-title').value=p.signatory_title||'';
   if($('org-require-tc'))$('org-require-tc').checked=Boolean(p.require_tc_kimlik);
   if($('org-is-default'))$('org-is-default').checked=Boolean(p.is_default);
   if($('org-profile-save-btn'))$('org-profile-save-btn').textContent='Profili güncelle';
   if($('org-profile-cancel-btn'))$('org-profile-cancel-btn').hidden=false;
   if($('org-legal-name'))$('org-legal-name').focus();
  });
  const delBtn=document.createElement('button');delBtn.type='button';delBtn.className='button secondary';delBtn.textContent='Sil';
  delBtn.addEventListener('click',async()=>{
   try{
    await api(`/api/org-profiles/${encodeURIComponent(p.id)}`,undefined,'DELETE');
    await loadOrgProfiles();
    resetOrgProfileForm();
    notice('Kurum profili silindi.');
   }catch(err){notice(err.message,true);}
  });
  acts.append(editBtn,delBtn);
  item.append(meta,acts);
  host.append(item);
 });
}
async function loadOrgProfiles(){
 try{
  const list=await api('/api/org-profiles');
  state.orgProfiles=Array.isArray(list)?list:[];
  renderOrgProfiles();
 }catch{}
}
function createEmptyStateEl(){
 const wrap=document.createElement('div');wrap.className='empty-state';
 const h3=document.createElement('h3');h3.textContent='Bugün ne üzerinde çalışalım?';
 const p=document.createElement('p');p.textContent='Arşivde bir konuyu araştırın, belgeleri karşılaştırın veya bir dosya hazırlatın.';
 wrap.append(h3,p);
 return wrap;
}
function createUserTurnEl(text, createdAt){
 const turn=document.createElement('div');turn.className='chat-turn user';
 const head=document.createElement('div');head.className='chat-turn-head';
 const who=document.createElement('span');who.textContent='Siz';
 const when=document.createElement('span');when.textContent=formatShortTime(createdAt);
 head.append(who,when);
 const body=document.createElement('div');body.className='chat-turn-user-text';body.textContent=text||'';
 turn.append(head,body);
 return turn;
}
function updateChatHeader(session){
 if(!$('active-chat-title')||!$('active-chat-meta'))return;
 if(session){
  $('active-chat-title').textContent=session.title||'Yeni sohbet';
  const msgCount=session.message_count!=null?session.message_count:(Array.isArray(session.messages)?session.messages.length:null);
  const parts=[];
  if(msgCount)parts.push(`${number(Math.ceil(msgCount/2))} soru`);
  if(session.model_name)parts.push(session.model_name);
  const tm=formatShortTime(session.updated_at);
  if(tm)parts.push(tm);
  $('active-chat-meta').textContent=parts.join(' · ')||'Kalıcı sohbet oturumu';
  if($('rename-chat-btn'))$('rename-chat-btn').hidden=false;
 }else{
  $('active-chat-title').textContent='Yeni sohbet';
  $('active-chat-meta').textContent='Kalıcı kayıt · Sohbet seçin veya yeni soru yazın';
  if($('rename-chat-btn'))$('rename-chat-btn').hidden=true;
 }
}
let titleSyncTimer=null;
function scheduleAsyncTitleSync(sessionId){
 if(!sessionId)return;
 if(titleSyncTimer)clearTimeout(titleSyncTimer);
 titleSyncTimer=setTimeout(async()=>{
  titleSyncTimer=null;
  try{
   await loadChatSessions();
   if(state.activeSessionId===sessionId){
    const meta=state.chatSessions.find(s=>s.id===sessionId);
    if(meta)updateChatHeader(meta);
   }
  }catch{}
 },1800);
}
function renderChatSessionsList(){
 const listEl=$('chat-sessions-list');
 if(!listEl)return;
 const filter=($('chat-filter')?$('chat-filter').value:'').toLocaleLowerCase('tr-TR').trim();
 const sessions=(state.chatSessions||[]).filter(s=>{
  if(!filter)return true;
  const hay=`${s.title||''} ${s.preview||s.last_preview||''}`.toLocaleLowerCase('tr-TR');
  return hay.includes(filter);
 });
 listEl.replaceChildren();
 if(!sessions.length){
  const p=document.createElement('p');p.className='muted small';
  p.textContent=(state.chatSessions&&state.chatSessions.length)?'Eşleşen sohbet bulunamadı.':'Henüz kayıtlı sohbet yok. İlk sorunuzla yeni bir sohbet başlar.';
  listEl.append(p);
  return;
 }
 sessions.forEach(s=>{
  const item=document.createElement('div');
  item.className='chat-session-item'+(s.id===state.activeSessionId?' active':'');
  item.dataset.sessionId=s.id;
  const openBtn=document.createElement('button');openBtn.type='button';openBtn.className='chat-session-btn';
  const title=document.createElement('span');title.className='chat-session-title';title.textContent=s.title||'Yeni sohbet';
  const sub=document.createElement('span');sub.className='chat-session-sub';
  const subParts=[formatShortTime(s.updated_at),s.message_count?`${s.message_count} mesaj`:''].filter(Boolean);
  sub.textContent=subParts.join(' · ')||s.preview||s.last_preview||'Boş sohbet';
  openBtn.append(title,sub);
  openBtn.addEventListener('click',()=>openChatSession(s.id));
  const delBtn=document.createElement('button');delBtn.type='button';delBtn.className='chat-delete-btn';
  delBtn.title='Sohbeti sil';
  delBtn.setAttribute('aria-label',`${s.title||'Sohbet'} oturumunu sil`);
  delBtn.textContent='×';
  delBtn.addEventListener('click',e=>{e.stopPropagation();deleteChatSession(s.id);});
  item.append(openBtn,delBtn);
  listEl.append(item);
 });
}
async function loadChatSessions({restoreActive=false}={}){
 try{
  const sessions=await api('/api/chats');
  state.chatSessions=Array.isArray(sessions)?sessions:[];
  if(restoreActive&&state.activeSessionId){
   const exists=state.chatSessions.some(s=>s.id===state.activeSessionId);
   if(exists)await openChatSession(state.activeSessionId,{navigate:false});
   else startNewChat({focus:false});
  }else{
   renderChatSessionsList();
  }
 }catch(error){
  if($('chat-sessions-list')&&!state.chatSessions.length){
   const p=document.createElement('p');p.className='muted small';p.textContent='Sohbet geçmişi yüklenemedi.';
   $('chat-sessions-list').replaceChildren(p);
  }
 }
}
async function openChatSession(sessionId,{navigate=true}={}){
 if(state.chatBusy){notice('Yanıt tamamlanırken sohbet değiştirilemez.',true);return;}
 try{
  const session=await api(`/api/chats/${encodeURIComponent(sessionId)}`);
  if(navigate)show('research');
  setActiveSessionId(session.id);
  const messages=Array.isArray(session.messages)?session.messages:[];
  updateChatHeader({...session,message_count:messages.length});
  renderChatSessionsList();
  const thread=$('chat-thread'),ans=$('answer');
  ans.className='answer';ans.replaceChildren();
  const frag=document.createDocumentFragment();
  let lastUserPrompt='',lastSources=[];
  if(!messages.length){
   ans.append(createEmptyStateEl());
  }else{
   messages.forEach(m=>{
    if(m.role==='user'){
     lastUserPrompt=m.content||'';
     frag.append(createUserTurnEl(m.content,m.created_at));
    }else{
     const box=document.createElement('div');box.className='chat-turn assistant';
     const cites=Array.isArray(m.citations)?m.citations:[];
     if(cites.length)lastSources=cites;
      renderCompletedAnswer({
       question:lastUserPrompt||session.title||'Araştırma',
       answer:m.content,
       meta:m.meta||m.provider_used||'',
       providerUsed:m.provider_used||'',
       sources:cites,
       notes:m.notes||[],
       thinking:m.thinking||'',
       executedScripts:m.executed_scripts||[],
       fileExports:m.file_exports||[],
       status:m.status||'completed',
       coverage:m.coverage||{},
       calculations:m.calculations||[],
       warnings:m.warnings||[],
       interactiveCards:Array.isArray(m.interactive_cards)?m.interactive_cards:[],
       createdAt:m.created_at,
       target:box,
       updateSources:false
      });
      frag.append(box);
     }
    });
   }
   frag.append(ans);
   thread.replaceChildren(frag);
   renderSources(lastSources);
  }catch(error){
   notice(error.message,true);
  }
 }
 function startNewChat({focus=true}={}){
  if(state.chatBusy){notice('Devam eden yanıt tamamlanana kadar bekleyin.',true);return;}
  setActiveSessionId(null);
  updateChatHeader(null);
  const ans=$('answer');
  ans.className='answer';
  ans.replaceChildren(createEmptyStateEl());
  if($('chat-thread'))$('chat-thread').replaceChildren(ans);
  renderSources([]);
  renderChatSessionsList();
  if(focus&&$('query'))$('query').focus();
 }
 async function renameActiveChat(){
  if(!state.activeSessionId)return;
  const current=($('active-chat-title')&&$('active-chat-title').textContent)||'';
  const next=window.prompt('Sohbet başlığını düzenleyin:',current);
  if(next==null||!next.trim())return;
  try{
   const updated=await api(`/api/chats/${encodeURIComponent(state.activeSessionId)}/rename`,{title:next.trim()});
   updateChatHeader(updated);
   await loadChatSessions();
   notice('Sohbet başlığı güncellendi.');
  }catch(error){
   notice(error.message,true);
  }
 }
 async function deleteChatSession(sessionId){
  if(state.chatBusy&&sessionId===state.activeSessionId){notice('Aktif yanıt sürerken bu sohbet silinemez.',true);return;}
  try{
   await api(`/api/chats/${encodeURIComponent(sessionId)}`,undefined,'DELETE');
   if(sessionId===state.activeSessionId)startNewChat({focus:false});
   await loadChatSessions();
   notice('Sohbet silindi.');
  }catch(error){
   notice(error.message,true);
  }
 }
 async function resumeBulkResearchTask(bulkTaskId,host,questionText){
  if(!bulkTaskId||!host||state.chatBusy)return;
  state.chatBusy=true;
  const statusBar=document.createElement('div');statusBar.className='stream-status';
  const spinner=document.createElement('span');spinner.className='loading-mark';spinner.setAttribute('aria-hidden','true');
  const statusText=document.createElement('span');statusText.textContent='Toplu araştırma kaldığı yerden sürdürülüyor…';
  statusBar.append(spinner,statusText);
  const liveBody=document.createElement('div');liveBody.className='answer-content';
  host.replaceChildren(statusBar,liveBody);
  let donePayload=null,streamedText='',latestSources=[],streamErr=null;
  try{
   await streamNdjson(`/api/bulk-research/${encodeURIComponent(bulkTaskId)}/resume`,{save_to_desktop:false},ev=>{
    if(ev.type==='status'){
     const prog=ev.progress;
     statusText.textContent=prog&&prog.candidate_docs_total!=null
      ?`${ev.message||'Taranıyor…'} (${prog.scanned_docs||0}/${prog.candidate_docs_total})`
      :(ev.message||statusText.textContent);
    }else if(ev.type==='sources'){
     latestSources=Array.isArray(ev.sources)?ev.sources:[];
     renderSources(latestSources);
    }else if(ev.type==='token'){
     streamedText+=ev.delta||'';
     if(streamedText)liveBody.replaceChildren(renderAnswer(streamedText));
    }else if(ev.type==='error'){
     streamErr=ev.message||'Sürdürme sırasında hata oluştu.';
    }else if(ev.type==='done'){
     donePayload=ev.payload||{};
    }
   });
   if(donePayload){
    renderCompletedAnswer({
     question:donePayload.question||questionText||'Toplu araştırma',
     answer:donePayload.answer_text||streamedText,
     meta:donePayload.status==='partial'?'Kanıtlı Toplu Araştırma · Kısmi':'Kanıtlı Toplu Araştırma · Excel Hazır',
     providerUsed:donePayload.provider_used||'bulk_research_pipeline',
     sources:donePayload.citations||latestSources,
     notes:donePayload.security_notes||[],
     fileExports:donePayload.file_exports||[],
     status:donePayload.status||'completed',
     coverage:donePayload.coverage||{},
     calculations:donePayload.calculations||[],
     warnings:donePayload.warnings||[],
     taskId:donePayload.task_id||bulkTaskId,
     createdAt:new Date().toISOString(),
     target:host
    });
    await loadChatSessions().catch(()=>{});
   }else if(streamErr){
    notice(streamErr,true);
   }
  }catch(err){
   notice((err&&err.message)||'Görev devam ettirilemedi.',true);
  }finally{
   state.chatBusy=false;
  }
 }
 function renderCompletedAnswer({question,answer,meta,providerUsed='',sources,notes,thinking,executedScripts,pdfExport,fileExports,status='completed',coverage={},calculations=[],warnings=[],interactiveCards=[],createdAt,target,updateSources=true}){
  const host=target||$('answer');
  const frag=document.createDocumentFragment();
  const normStatus=String(status||'completed').toLowerCase();
  const effCoverage=(coverage&&typeof coverage==='object')?{...coverage}:{};
  if(providerUsed&&!effCoverage.provider_used)effCoverage.provider_used=providerUsed;
  const rawCards=Array.isArray(interactiveCards)?interactiveCards:[];
  const hasPendingCard=normStatus==='needs_clarification'||rawCards.some(c=>c&&String(c.status||'pending').toLowerCase()!=='answered');
  const canExport=normStatus!=='failed'&&normStatus!=='cancelled'&&!hasPendingCard;
  const taskId=effCoverage.task_id||null;
  const head=document.createElement('div');head.className='chat-turn-head';
  const who=document.createElement('span');who.textContent=createdAt?`İstanbulzemin AI · ${formatShortTime(createdAt)}`:'İstanbulzemin AI';
  head.append(who);
  if(Array.isArray(sources)&&sources.length){
   const srcBtn=document.createElement('button');srcBtn.type='button';srcBtn.className='text-button';
   srcBtn.textContent=`Kaynakları göster (${sources.length})`;
   srcBtn.addEventListener('click',()=>renderSources(sources));
   head.append(srcBtn);
  }
  frag.append(head);
  const statusMap={completed:'Doğrulandı',partial:'Kısmi / Eksik',failed:'Başarısız / Hata',cancelled:'İptal Edildi',needs_clarification:'Açıklama Gerekli'};
  const scopeMap={archive:'Arşiv Kanıtlı',general:'Genel Bilgi',web:'Web Kaynaklı',mixed:'Arşiv + Web'};
  const label=document.createElement('div');label.className='meta';
  const left=document.createElement('span');left.textContent=meta||'Yanıt özeti';
  const badges=document.createElement('span');badges.className='contract-badges';
  const stPill=document.createElement('span');stPill.className=`status-pill status-${statusMap[normStatus]?normStatus:'partial'}`;stPill.textContent=statusMap[normStatus]||normStatus;
  badges.append(stPill);
  if(effCoverage.knowledge_type){
   const scPill=document.createElement('span');scPill.className='status-pill scope-pill';scPill.textContent=scopeMap[effCoverage.knowledge_type]||effCoverage.knowledge_type;
   badges.append(scPill);
  }
  label.append(left,badges);
  frag.append(label);

 // 1. Kısa Cevap / Ana Yanıt
 const shortSec=document.createElement('section');shortSec.className='answer-section answer-section-primary';
 shortSec.append(renderAnswer(answer||'Yanıt içeriği boş.'));
 frag.append(shortSec);

 // 1b. Etkileşimli Soru Kartları (HER ZAMAN Kanıtlar bölümünün üstünde; yüklenemezse açık kurtarma kartı!)
 const cardsHolder=document.createElement('div');cardsHolder.className='question-cards-holder';
 let cardRenderFailure=false;
 rawCards.forEach(c=>{
  if(!c||!c.question_id||!c.document_id){cardRenderFailure=true;return;}
  try{
   cardsHolder.append(buildQuestionCard(c));
  }catch(err){
   cardRenderFailure=true;
   if(typeof console!=='undefined'&&console.error)console.error('Soru kartı çizilemedi:',err);
  }
 });
 if(cardsHolder.childNodes.length){
  frag.append(cardsHolder);
 }else if(normStatus==='needs_clarification'||cardRenderFailure){
  const fallbackHolder=document.createElement('div');fallbackHolder.className='question-cards-holder';
  fallbackHolder.append(buildQuestionFallbackCard({
   documentId:effCoverage.document_id||null,
   sessionId:state.activeSessionId||null,
   reason:cardRenderFailure
    ?'Soru kartı verisi eksik veya hatalı olduğu için seçenekler gösterilemedi.'
    :'Bu yanıt için bekleyen seçim kartı yüklenemedi. Aşağıdaki düğmeyle sunucudan yeniden yükleyebilirsiniz.'
  }));
  frag.append(fallbackHolder);
 }

 // 2. Kanıtlar (İddialarla eşleşen kaynak bağlantıları — bekleyen sorunun altında)
 if(Array.isArray(sources)&&sources.length){
  const evSec=document.createElement('section');evSec.className='answer-section answer-evidence-bar';
  const evTitle=document.createElement('strong');evTitle.className='section-mini-title';evTitle.textContent=`Kanıtlar (${sources.length})`;
  const evList=document.createElement('div');evList.className='evidence-chips';
  sources.slice(0,6).forEach(s=>{
   const name=s.file_name||s.title||s.url||'Kaynak';
   const loc=[s.page_number?`s.${s.page_number}`:'',s.version_id!=null?`v${s.version_id}`:'',s.cell_address?s.cell_address:''].filter(Boolean).join(' · ');
   const chipLabel=loc?`${name} (${loc})`:name;
   if(s.doc_id){
    const btn=document.createElement('button');btn.type='button';btn.className='evidence-chip';btn.textContent=`${chipLabel} ↗`;
    btn.addEventListener('click',()=>openSource(s.doc_id,s.version_id!=null?s.version_id:null));
    evList.append(btn);
   }else if(s.url&&/^https?:\/\//i.test(s.url)){
    const a=document.createElement('a');a.className='evidence-chip';a.href=s.url;a.target='_blank';a.rel='noopener noreferrer';a.textContent=`${chipLabel} ↗`;
    evList.append(a);
   }else{
    const span=document.createElement('span');span.className='evidence-chip is-static';span.textContent=chipLabel;
    evList.append(span);
   }
  });
  evSec.append(evTitle,evList);
  frag.append(evSec);
 }

 // 3. Hesaplama (İşlem, kullanılan satırlar, filtreler ve birim)
 if(Array.isArray(calculations)&&calculations.length){
  const calcSec=document.createElement('section');calcSec.className='answer-section answer-calc-bar';
  const calcTitle=document.createElement('strong');calcTitle.className='section-mini-title';calcTitle.textContent=`Hesaplama (${calculations.length})`;
  const ul=document.createElement('ul');ul.className='section-mini-list';
  calculations.slice(0,8).forEach(c=>{
   const li=document.createElement('li');
   const unitStr=c.unit?` (${c.unit})`:'';
   const vStr=c.verified===false?' — doğrulanmadı':'';
   li.textContent=`${c.operation||'HESAP'}: ${c.expression||''} = ${c.result||c.formatted_result||''}${unitStr}${vStr}`;
   ul.append(li);
  });
  calcSec.append(calcTitle,ul);
  frag.append(calcSec);
 }

 // 4. Kapsam ve Eksikler
 const cleanWarnings=Array.isArray(warnings)?warnings.filter(w=>String(w||'').trim()):[];
 const scopeParts=[];
 if(coverage&&coverage.knowledge_type)scopeParts.push(`Bilgi türü: ${scopeMap[coverage.knowledge_type]||coverage.knowledge_type}`);
 if(coverage&&coverage.sources_count!=null)scopeParts.push(`Kaynak: ${coverage.sources_count}`);
 if(coverage&&Array.isArray(coverage.document_coverage)&&coverage.document_coverage.length){
  const dc=coverage.document_coverage[0];
  if(dc&&dc.total_chars)scopeParts.push(`Belge kapsamı: %${Math.round((dc.coverage_ratio||0)*100)} (${dc.covered_chars}/${dc.total_chars} kr.)`);
 }
 if(coverage&&coverage.missing_evidence)scopeParts.push('Eksik kanıt bildirildi');
 if(coverage&&coverage.truncated)scopeParts.push('Akış kesildi');
 if(cleanWarnings.length||normStatus!=='completed'||scopeParts.length){
  const warnBox=document.createElement('div');warnBox.className='warning-banner'+(normStatus==='failed'||normStatus==='cancelled'?' is-failed':(normStatus==='completed'&&!cleanWarnings.length?' is-ok':''));
  const strong=document.createElement('strong');
  strong.textContent=normStatus==='failed'?'Kapsam ve Eksikler — Doğrulama/akış hatası:':(normStatus==='cancelled'?'Kapsam ve Eksikler — Görev iptal edildi:':(normStatus==='needs_clarification'?'Kapsam ve Eksikler — Netleştirme gerekli:':(cleanWarnings.length||normStatus!=='completed'?'Kapsam ve Eksikler:':'Kapsam Özeti:')));
  warnBox.append(strong);
  if(scopeParts.length){
   const sp=document.createElement('p');sp.className='small muted';sp.textContent=scopeParts.join(' · ');warnBox.append(sp);
  }
  if(cleanWarnings.length){
   const ul=document.createElement('ul');
   cleanWarnings.forEach(w=>{const li=document.createElement('li');li.textContent=String(w);ul.append(li);});
   warnBox.append(ul);
  }
  frag.append(warnBox);
 }

 // 5. İşlemler (Yalnızca doğrulanmış / bekleyen sorusu olmayan çıktılar için)
 const pdfHolder=document.createElement('div');
 const rawExports=Array.isArray(fileExports)&&fileExports.length?fileExports:(pdfExport&&pdfExport.download_url?[pdfExport]:[]);
 const verifiedExports=canExport?rawExports.filter(f=>f&&f.download_url&&(!f.validation||f.validation.valid!==false)):[];
 verifiedExports.forEach(f=>pdfHolder.append(buildPdfBanner(f)));
 frag.append(pdfHolder);

 if(answer){
  const actions=document.createElement('div');actions.className='answer-actions';
  const firstArchive=Array.isArray(sources)?sources.find(s=>s&&s.doc_id):null;
  if(firstArchive&&!hasPendingCard){
   const btnOpenSrc=document.createElement('button');btnOpenSrc.type='button';btnOpenSrc.className='button secondary';btnOpenSrc.textContent='Kaynağı Aç';
   btnOpenSrc.addEventListener('click',()=>openSource(firstArchive.doc_id,firstArchive.version_id!=null?firstArchive.version_id:null));
   actions.append(btnOpenSrc);
  }
  if(canExport){
   const layoutSelect=document.createElement('select');layoutSelect.className='pdf-layout-select';layoutSelect.setAttribute('aria-label','PDF düzeni');
   [['plain','PDF Düzeni: Sade Belge'],['official_letter','PDF Düzeni: Resmî Yazışma'],['form','PDF Düzeni: Form / Tablo'],['table_only','PDF Düzeni: Sadece Tablo'],['corporate','PDF Düzeni: Kurumsal Rapor']].forEach(([val,lbl])=>{
    const opt=document.createElement('option');opt.value=val;opt.textContent=lbl;layoutSelect.append(opt);
   });
   const qNorm=(question||'').toLocaleLowerCase('tr-TR');
   if(/sadece tablo|yaln[ıi]zca tablo|yaln[ıi]z tablo|s[ıi]rf tablo/.test(qNorm))layoutSelect.value='table_only';
   else if(/kurumsal rapor|kurumsal pdf|kurumsal [sş]ablon|y[oö]netici [oö]zet|resmi rapor|denetim raporu|rapor manifesti/.test(qNorm))layoutSelect.value='corporate';
   else if(/atama formu|g[oö]revlendirme formu|bilgileri tablo halinde|tablo halinde|tablo [sş]eklinde|form d[uü]zeni|form olarak|formu haz[ıi]rla/.test(qNorm))layoutSelect.value='form';
   else if(/atama yaz[ıi]s[ıi]|g[oö]revlendirme yaz[ıi]s[ıi]|resm[îiı] yaz[ıi]|yaz[ıi][sş]ma d[uü]zeni/.test(qNorm))layoutSelect.value='official_letter';
   else layoutSelect.value='plain';
   const btnPdf=document.createElement('button');btnPdf.type='button';btnPdf.className='button secondary';btnPdf.textContent='PDF İndir';
   const btnExcel=document.createElement('button');btnExcel.type='button';btnExcel.className='button secondary';btnExcel.textContent='Excel İndir';
   const btnDesktop=document.createElement('button');btnDesktop.type='button';btnDesktop.className='button secondary';btnDesktop.textContent='Masaüstüne Kaydet';
   const headingMatch=(answer||'').match(/^\s*#{1,6}\s+(.+?)\s*$/m);
   const pdfTitle=((headingMatch&&headingMatch[1])||question||($('active-chat-title')&&$('active-chat-title').textContent)||'Belge').trim().slice(0,100);
   const cleanCalcs=Array.isArray(calculations)?calculations.filter(c=>String((c&&c.operation)||'').toUpperCase()!=='PYTHON_EXEC'):[];
    const runPdf=async saveDesktop=>{
     const selLayout=layoutSelect.value||'plain';
     btnPdf.disabled=true;btnDesktop.disabled=true;layoutSelect.disabled=true;
     try{
      const pdfPayload={
       title:pdfTitle,
       markdown_text:answer,
       save_to_desktop:saveDesktop,
       status:normStatus,
       warnings:cleanWarnings,
       coverage:selLayout==='corporate'?effCoverage:null,
       calculations:selLayout==='table_only'||selLayout==='official_letter'?[]:cleanCalcs,
       citations:selLayout==='table_only'||selLayout==='official_letter'?[]:(Array.isArray(sources)?sources:[]),
       task_id:selLayout==='corporate'?taskId:null,
       layout_mode:selLayout==='table_only'?'plain':selLayout,
       document_type:selLayout,
       corporate_template:selLayout==='corporate',
       table_only:selLayout==='table_only',
       user_request:question||'',
       document_id:effCoverage.document_id||null,
      };
      const res=await api('/api/export/pdf',pdfPayload);
      pdfHolder.replaceChildren(buildPdfBanner(res));
      if(!saveDesktop){const a=document.createElement('a');a.href=res.download_url;a.download=res.file_name;a.click();}
      else notice(`PDF masaüstüne kaydedildi: ${res.desktop_path}`);
     }catch(err){notice(err.message,true);}finally{btnPdf.disabled=false;btnDesktop.disabled=false;layoutSelect.disabled=false;}
    };
    const runExcel=async()=>{
     btnExcel.disabled=true;
     try{
      const res=await api('/api/export/excel',{title:pdfTitle,status:normStatus,warnings:cleanWarnings,coverage:effCoverage,calculations:cleanCalcs,citations:Array.isArray(sources)?sources:[],task_id:taskId});
      pdfHolder.replaceChildren(buildPdfBanner(res));
      const a=document.createElement('a');a.href=res.download_url;a.download=res.file_name;a.click();
     }catch(err){notice(err.message,true);}finally{btnExcel.disabled=false;}
    };
    btnPdf.addEventListener('click',()=>runPdf(false));
    btnExcel.addEventListener('click',runExcel);
    btnDesktop.addEventListener('click',()=>runPdf(true));
    actions.append(layoutSelect,btnPdf,btnExcel,btnDesktop);
   }
   if(effCoverage.resumable_bulk_task_id&&normStatus==='partial'){
    const btnResume=document.createElement('button');btnResume.type='button';btnResume.className='button primary-cta';btnResume.textContent='Devam et';
    btnResume.addEventListener('click',()=>resumeBulkResearchTask(effCoverage.resumable_bulk_task_id,host,question));
    actions.append(btnResume);
   }
   const btnCopy=document.createElement('button');btnCopy.type='button';btnCopy.className='button secondary';btnCopy.textContent='Metni Kopyala';
   btnCopy.addEventListener('click',async()=>{try{await navigator.clipboard.writeText(answer);notice('Yanıt panoya kopyalandı.');}catch{notice('Panoya kopyalanamadı.',true);}});
   actions.append(btnCopy);
   frag.append(actions);
  }

  // 6. İsteğe Bağlı Açılan Teknik Yürütme Ayrıntıları
  const techLines=[];
  if(taskId)techLines.push(`Görev Kimliği: ${taskId}`);
  if(Array.isArray(notes)&&notes.length)notes.forEach(n=>techLines.push(String(n)));
  if(techLines.length)frag.append(buildDetailsBlock(`Teknik yürütme özeti (${techLines.length})`,techLines,false));
  if(executedScripts&&executedScripts.length){
   const txt=executedScripts.map((sc,idx)=>`# Adım ${idx+1} (exit=${sc.returncode})\n${sc.code}\n${sc.stdout?'\n[stdout]\n'+sc.stdout:''}${sc.stderr?'\n[stderr]\n'+sc.stderr:''}`).join('\n\n---\n\n');
   frag.append(buildDetailsBlock(`Çalıştırılan Python kodu (${executedScripts.length})`,txt,true));
  }
  if(thinking&&thinking.trim())frag.append(buildDetailsBlock('Model düşünme süreci',thinking.trim(),true));
  host.replaceChildren(frag);
  if(updateSources)renderSources(sources||[]);
 }
 async function submitQuery(event){
  event.preventDefault();
  if(state.chatBusy)return;
  const q=$('query').value.trim();if(!q)return;
  const button=$('query-form').querySelector('button[type=submit]');
  const cancelBtn=$('query-cancel-btn');
  const abortController=new AbortController();
  state.chatBusy=true;button.disabled=true;
  state.activeAbortController=abortController;
  state.activeTaskId=null;
  let cancelledByUser=false;
  let statusTextEl=null;
  const onCancelClick=()=>{
   cancelledByUser=true;
   if(cancelBtn)cancelBtn.disabled=true;
   if(statusTextEl)statusTextEl.textContent='Görev durduruluyor…';
   if(state.activeTaskId){
    fetch(`/api/tasks/${encodeURIComponent(state.activeTaskId)}/cancel`,{method:'POST'}).catch(()=>{});
   }
   try{abortController.abort('user_cancelled');}catch{}
  };
  if(cancelBtn){
   cancelBtn.hidden=false;
   cancelBtn.disabled=false;
   cancelBtn.addEventListener('click',onCancelClick);
  }
  const choice=$('local-model-select').value;
  const cloud=choice==='@cloud';
  const mode=cloud?'assistant_cloud':'assistant';
  const selectedModel=cloud?state.cloudInfo?.model:(choice||state.activeModel||null);
  const providerNames={local_qwen3:'Yerel model',cloud_gemini:'Bulut modeli (Gemini)',cloud_antigravity_cli:'Antigravity CLI',python_analytics:'Kaynak hücrelerle hesaplama',research_agent:'Kaynak araştırması',deterministic_analytics:'Kesin tablo analizi',knowledge_graph:'Bilgi grafı',official_document_workflow:'Resmî Belge Asistanı',general_pdf_workflow:'Belge Hazırlama Asistanı',bulk_research_pipeline:'Kanıtlı Toplu Araştırma',extractive_fallback:'Model yanıtı alınamadı · Kaynak alıntıları',none:'Yeterli kanıt bulunamadı'};
  const thread=$('chat-thread'),ans=$('answer');
  let turnBox=null,streamedTextState='',streamedThinkState='',latestSourcesState=[];
  try{
   if(!state.activeSessionId){
    const created=await api('/api/chats',{mode,model_name:selectedModel});
    setActiveSessionId(created.id);
   }
   const prevTurn=ans.querySelector('.chat-turn.assistant');
   if(prevTurn)thread.insertBefore(prevTurn,ans);
   ans.replaceChildren();
   thread.insertBefore(createUserTurnEl(q,new Date().toISOString()),ans);
   $('query').value='';
   turnBox=document.createElement('div');turnBox.className='chat-turn assistant';
   ans.append(turnBox);
   ans.setAttribute('aria-busy','true');
   $('sources').textContent='Kaynaklar bekleniyor…';
   turnBox.scrollIntoView({block:'nearest'});
   {
    const endpoint='/api/assistant/stream';
    const payload={question:q,prefer_cloud:cloud,session_id:state.activeSessionId};
    if(!cloud && selectedModel)payload.local_model=selectedModel;
    const statusBar=document.createElement('div');statusBar.className='stream-status';
    const spinner=document.createElement('span');spinner.className='loading-mark';spinner.setAttribute('aria-hidden','true');
    const statusText=document.createElement('span');statusText.textContent='İsteğiniz inceleniyor…';
    statusTextEl=statusText;
    const draftBadge=document.createElement('span');draftBadge.className='draft-badge';draftBadge.textContent='Taslak yanıt üretiliyor (henüz doğrulanmadı)';
    statusBar.append(spinner,statusText,draftBadge);
    const metaBar=document.createElement('div');metaBar.className='meta';metaBar.hidden=true;
    const thinkDet=buildDetailsBlock('Düşünme süreci (canlı)','',true);thinkDet.classList.add('think-live');thinkDet.hidden=true;
    const thinkPre=thinkDet.querySelector('pre');
    const liveBody=document.createElement('div');liveBody.className='answer-content';
    turnBox.replaceChildren(statusBar,metaBar,thinkDet,liveBody);
    let donePayload=null,streamError=null,streamCancelled=false,lastRenderAt=0,ctxInfo=null,metaModel=null,metaThink=null;
    const flushPreview=(force=false)=>{
     const now=Date.now();if(!force&&now-lastRenderAt<70)return;lastRenderAt=now;
     if(streamedTextState)liveBody.replaceChildren(renderAnswer(streamedTextState));
    };
    await streamNdjson(endpoint,payload,ev=>{
     if(ev.task_id)state.activeTaskId=ev.task_id;
     if(ev.type==='session'&&ev.session_id){
      setActiveSessionId(ev.session_id);
      if(ev.title&&$('active-chat-title'))$('active-chat-title').textContent=ev.title;
      if($('rename-chat-btn'))$('rename-chat-btn').hidden=false;
     }
     else if(ev.type==='status'){
      const prog=ev.progress;
      statusText.textContent=prog&&prog.candidate_docs_total!=null
       ?`${ev.message||'Taranıyor…'} · ${prog.scanned_docs||0}/${prog.candidate_docs_total} belge · ${prog.candidate_entities||0} aday`
       :(ev.message||statusText.textContent);
     }
     else if(ev.type==='meta'){
      ctxInfo=ev.num_ctx?`context: ${number(ev.num_ctx)}`:null;
      if(ev.model)metaModel=ev.model;
      if(typeof ev.think==='boolean')metaThink=ev.think;
      const parts=[];
      if(metaModel)parts.push(`Model: ${metaModel}`);
      if(typeof metaThink==='boolean')parts.push(`Düşünme: ${metaThink?'Açık':'Kapalı'}`);
      if(ctxInfo)parts.push(ctxInfo);
      if(parts.length){metaBar.textContent=parts.join(' · ');metaBar.hidden=false;}
     }
     else if(ev.type==='sources'){latestSourcesState=Array.isArray(ev.sources)?ev.sources:[];renderSources(latestSourcesState);}
     else if(ev.type==='thinking'){if(thinkDet.hidden){thinkDet.hidden=false;thinkDet.open=true;}streamedThinkState+=ev.delta||'';thinkPre.textContent=streamedThinkState;thinkPre.scrollTop=thinkPre.scrollHeight;}
     else if(ev.type==='token'){streamedTextState+=ev.delta||'';flushPreview(false);}
     else if(ev.type==='error'){streamError=ev.message||'Akış sırasında beklenmeyen bir hata oluştu.';statusText.textContent='Hata oluştu';}
     else if(ev.type==='cancelled'){streamCancelled=true;streamError=ev.message||'Görev durduruldu.';statusText.textContent='Görev durduruldu';}
     else if(ev.type==='done'){donePayload=ev.payload||{};}
    },{signal:abortController.signal});
    flushPreview(true);
    if(donePayload){
     {
      const baseProvider=providerNames[donePayload.provider_used]||donePayload.provider_used||'yerel';
      const baseMeta=metaModel||baseProvider;
      const metaParts=[baseMeta];
      if(typeof metaThink==='boolean')metaParts.push(`Düşünme: ${metaThink?'Açık':'Kapalı'}`);
      if(ctxInfo)metaParts.push(ctxInfo);
      renderCompletedAnswer({question:q,answer:donePayload.answer_text||streamedTextState,meta:metaParts.join(' · '),providerUsed:donePayload.provider_used||'',sources:donePayload.citations||[],notes:donePayload.security_notes||[],thinking:donePayload.thinking||streamedThinkState,executedScripts:donePayload.executed_scripts||[],pdfExport:donePayload.pdf_export,fileExports:donePayload.file_exports||[],status:donePayload.status||'completed',coverage:donePayload.coverage||{},calculations:donePayload.calculations||[],warnings:donePayload.warnings||[],interactiveCards:Array.isArray(donePayload.interactive_cards)?donePayload.interactive_cards:[],taskId:donePayload.task_id||state.activeTaskId,createdAt:new Date().toISOString(),target:turnBox});
     }
    }else if(streamCancelled||cancelledByUser){
     renderCompletedAnswer({question:q,answer:streamedTextState||'Görev kullanıcı tarafından durduruldu.',meta:'İptal edildi',providerUsed:'cancelled',sources:latestSourcesState,notes:[],thinking:streamedThinkState,status:'cancelled',warnings:[streamError||'Görev tamamlanmadan durduruldu.'],taskId:state.activeTaskId,createdAt:new Date().toISOString(),target:turnBox});
    }else if(streamError){
     renderCompletedAnswer({question:q,answer:streamedTextState||streamError,meta:'Akış hatası',providerUsed:'stream_error',sources:latestSourcesState,notes:[],thinking:streamedThinkState,status:'failed',warnings:[streamError],taskId:state.activeTaskId,createdAt:new Date().toISOString(),target:turnBox});
    }else{
     renderCompletedAnswer({question:q,answer:streamedTextState||'Sunucu akışı tamamlanamadı.',meta:'Kesilmiş akış (doğrulanmadı)',providerUsed:'stream_interrupted',sources:latestSourcesState,notes:[],thinking:streamedThinkState,status:'partial',warnings:['Akış tamamlandı sinyali alınmadan sona erdi; yanıt doğrulanmamış olabilir.'],taskId:state.activeTaskId,createdAt:new Date().toISOString(),target:turnBox});
    }
   }
   await loadChatSessions();
   const activeMeta=state.chatSessions.find(s=>s.id===state.activeSessionId);
   if(activeMeta)updateChatHeader(activeMeta);
   scheduleAsyncTitleSync(state.activeSessionId);
  }catch(error){
   const isAbort=Boolean((error&&error.name==='AbortError')||cancelledByUser);
   if(turnBox){
    renderCompletedAnswer({
     question:q,
     answer:streamedTextState||(isAbort?'Görev durduruldu.':('İşlem tamamlanamadı: '+(error&&error.message?error.message:'Bilinmeyen hata'))),
     meta:isAbort?'İptal edildi':'Bağlantı veya akış hatası',
     providerUsed:isAbort?'cancelled':'stream_error',
     sources:latestSourcesState,
     notes:[],
     thinking:streamedThinkState,
     status:isAbort?'cancelled':'failed',
     warnings:[isAbort?'İşlem kullanıcı tarafından durduruldu.':(error&&error.message?error.message:'İstek tamamlanamadı.')],
     taskId:state.activeTaskId,
     createdAt:new Date().toISOString(),
     target:turnBox
    });
   }else{
    ans.textContent=(isAbort?'Görev durduruldu.':'İşlem tamamlanamadı: '+(error&&error.message?error.message:'Bilinmeyen hata'));
   }
   if(!latestSourcesState.length)renderSources([]);
   await loadChatSessions().catch(()=>{});
  }finally{
   if(cancelBtn){cancelBtn.removeEventListener('click',onCancelClick);cancelBtn.hidden=true;cancelBtn.disabled=false;}
   state.activeAbortController=null;
   state.activeTaskId=null;
   state.chatBusy=false;
   button.disabled=false;
   ans.setAttribute('aria-busy','false');
  }
 }
async function runForm(event,action){event.preventDefault();const button=event.target.querySelector('button[type=submit]');button.disabled=true;try{await action();}catch(error){notice(error.message,true);}finally{button.disabled=false;}}
document.querySelectorAll('[data-view]').forEach(b=>b.addEventListener('click',()=>show(b.dataset.view)));document.querySelectorAll('[data-go]').forEach(b=>b.addEventListener('click',()=>show(b.dataset.go)));
$('refresh').addEventListener('click',refresh);
$('quick-form').addEventListener('submit',e=>{e.preventDefault();const q=$('quick-query').value.trim();if(!q)return;startNewChat({focus:false});$('query').value=q;$('quick-query').value='';show('research');$('query-form').requestSubmit();});
$('query-form').addEventListener('submit',submitQuery);
if($('new-chat-btn'))$('new-chat-btn').addEventListener('click',()=>{show('research');startNewChat({focus:true});});
if($('chat-filter'))$('chat-filter').addEventListener('input',renderChatSessionsList);
if($('rename-chat-btn'))$('rename-chat-btn').addEventListener('click',renameActiveChat);
$('local-model-select').addEventListener('change',event=>{
 state.modelChoice=event.target.value;
 try{localStorage.setItem('iz_chat_model',state.modelChoice);}catch{}
});
$('query').addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.key==='Enter'){e.preventDefault();$('query-form').requestSubmit();}});
$('doc-filter').addEventListener('input',()=>{state.page=0;renderDocuments();});$('problem-only').addEventListener('change',()=>{state.page=0;renderDocuments();});$('prev-page').addEventListener('click',()=>{state.page--;renderDocuments();});$('next-page').addEventListener('click',()=>{state.page++;renderDocuments();});
$('analysis-doc').addEventListener('change',()=>{$('analysis-sheet').value='';loadAnalyticsTables($('analysis-doc').value);});
$('analysis-sheet').addEventListener('input',updateColumnHints);
$('scan-form').addEventListener('submit',e=>runForm(e,async()=>{$('scan-result').textContent='Tarama sürüyor; sonuç bekleniyor…';try{const result=await api('/api/scan',{directories:[$('scan-path').value.trim()]});$('scan-result').textContent=`Tarama tamamlandı. ${number(result.total_files)} dosya incelendi.`;await refresh();}catch(error){$('scan-result').textContent='Tarama tamamlanamadı.';throw error;}}));
if($('jobs-model-select'))$('jobs-model-select').addEventListener('change',()=>applyJobsModelSettings({model:$('jobs-model-select').value}));
if($('jobs-think-toggle'))$('jobs-think-toggle').addEventListener('change',()=>applyJobsModelSettings({thinkEnabled:$('jobs-think-toggle').checked}));
document.querySelectorAll('[data-open-model-manager]').forEach(b=>b.addEventListener('click',openModelManager));
if($('model-manager-close'))$('model-manager-close').addEventListener('click',closeModelManager);
if($('model-manager-refresh-btn'))$('model-manager-refresh-btn').addEventListener('click',()=>{refreshLocalModelsList().catch(err=>notice(err.message,true));});
if($('hf-model-pull-form'))$('hf-model-pull-form').addEventListener('submit',handleModelPullSubmit);
if($('hf-model-pull-cancel-btn'))$('hf-model-pull-cancel-btn').addEventListener('click',()=>{if(modelPullAbortController){try{modelPullAbortController.abort('user_cancelled');}catch{}}});
document.querySelectorAll('[data-job]').forEach(b=>b.addEventListener('click',async()=>{b.disabled=true;try{const payload=b.dataset.job==='start'?{model:($('jobs-model-select')&&$('jobs-model-select').value)||undefined,think_enabled:$('jobs-think-toggle')?Boolean($('jobs-think-toggle').checked):undefined}:{};const result=await api('/api/jobs/'+b.dataset.job,payload);notice(result.message||'İşlem tamamlandı.');await refreshJobs();}catch(error){notice(error.message,true);}finally{b.disabled=false;}}));
$('analytics-form').addEventListener('submit',e=>runForm(e,async()=>{const data=await api('/api/analytics/calculate',{doc_id:Number($('analysis-doc').value),target_column:$('analysis-column').value.trim(),sheet_name:$('analysis-sheet').value.trim()||null,operation:$('analysis-operation').value});$('analysis-result').textContent=`Sonuç: ${number(data.result_value)} ${data.currency_or_unit||''}\nKatkı veren kayıt: ${number(data.row_count)}\n\n`+(data.contributing_cells||[]).map(c=>`${c.file_name} · ${c.sheet_name}!${c.cell_address}: ${c.raw_value}`).join('\n');}));
$('pii-form').addEventListener('submit',e=>runForm(e,async()=>{const data=await api('/api/security/mask-pii',{text:$('pii-text').value});$('pii-result').textContent=data.masked_text;}));
if($('org-profile-form'))$('org-profile-form').addEventListener('submit',e=>runForm(e,async()=>{const editId=($('org-profile-id')&&$('org-profile-id').value||'').trim();const body={legal_name:$('org-legal-name').value.trim(),address:$('org-address').value.trim(),signatory_name:$('org-signatory-name').value.trim(),signatory_title:$('org-signatory-title').value.trim(),require_tc_kimlik:Boolean($('org-require-tc').checked),is_default:Boolean($('org-is-default').checked)};if(editId){await api(`/api/org-profiles/${encodeURIComponent(editId)}`,body,'PUT');notice('Kurum profili güncellendi.');}else{await api('/api/org-profiles',body,'POST');notice('Kurum profili kaydedildi.');}resetOrgProfileForm();await loadOrgProfiles();}));
if($('org-profile-cancel-btn'))$('org-profile-cancel-btn').addEventListener('click',resetOrgProfileForm);
$('backup-form').addEventListener('submit',e=>runForm(e,async()=>{const bdir=$('backup-path').value.trim();const data=await api('/api/backup/create',{backup_dir:bdir});$('backup-result').textContent=`Yedek oluşturuldu: ${data.snapshot_id}\nBelge: ${number(data.total_documents)} · Parça: ${number(data.total_chunks)} · İlişki: ${number(data.total_relations)}`;if($('backup-manifest-path'))$('backup-manifest-path').value=bdir.replace(/[\\/]+$/,'')+'/'+data.snapshot_id+'/manifest.json';}));
if($('backup-verify-form'))$('backup-verify-form').addEventListener('submit',e=>runForm(e,async()=>{const mpath=$('backup-manifest-path').value.trim();const data=await api('/api/backup/verify',{manifest_path:mpath});$('backup-result').textContent=`Doğrulama: ${data.valid?'GEÇERLİ':'GEÇERSİZ'}\n${data.message||''}`;}));
if(window.matchMedia('(max-width:720px)').matches)document.querySelector('.rail-history').open=false;
show(location.hash.slice(1)||'research');loadChatSessions({restoreActive:true});refresh();loadOrgProfiles();setInterval(()=>{if(!document.hidden)refreshJobs().catch(error=>{$('job-result').textContent='Kuyruk durumu alınamadı: '+error.message;});},8000);


let sourceDocumentId=null,sourceRequest=0,activeSourceQuestionCtx=null;
function syncSourceQuestionBar(){
 const bar=$('source-question-bar'),ctxEl=$('source-question-context');
 if(!bar)return;
 if(activeSourceQuestionCtx&&typeof activeSourceQuestionCtx.onSelect==='function'){
  bar.hidden=false;
  if(ctxEl)ctxEl.textContent=activeSourceQuestionCtx.label||'Bu kaynak soru kartından inceleniyor.';
 }else{
  bar.hidden=true;
  if(ctxEl)ctxEl.textContent='';
 }
}
async function openSource(docId,preferredVersionId=null,questionCtx=null){
 sourceDocumentId=docId;const token=++sourceRequest;
 activeSourceQuestionCtx=(questionCtx&&typeof questionCtx.onSelect==='function')?questionCtx:null;
 syncSourceQuestionBar();
 if(!$('source-dialog').open)$('source-dialog').showModal();
 $('source-info').textContent='Kaynak geçmişi yükleniyor…';$('source-text').textContent='';$('source-sections').replaceChildren();$('source-card').replaceChildren();
 try{const versions=await api(`/api/archive/documents/${docId}/versions`);if(token!==sourceRequest)return;
 $('source-version').replaceChildren(...versions.map(v=>new Option(`Sürüm ${v.version_number}${v.is_active?' · Güncel':' · Geçmiş'} · ${v.recorded_at.slice(0,10)}`,String(v.id))));
 if(preferredVersionId!==null&&preferredVersionId!==undefined&&versions.some(v=>String(v.id)===String(preferredVersionId))){$('source-version').value=String(preferredVersionId);}
 if(versions.length)await loadSourceVersion();else $('source-info').textContent='Sürüm bulunamadı.';
 }catch(error){$('source-info').textContent=error.message;}
}
async function loadSourceVersion(){
 const token=++sourceRequest,docId=sourceDocumentId,version=$('source-version').value;
 $('source-info').textContent='Sürüm yükleniyor…';$('source-original').hidden=true;$('source-section-title').textContent='Kaynak metni';$('source-location').textContent='';
 try{const base=`/api/archive/documents/${docId}/versions/${version}`;
 const [data,hierarchy]=await Promise.all([api(base+'/source'),api(base+'/hierarchy')]);if(token!==sourceRequest)return;
 $('source-path').textContent=data.file_path;$('source-sections').replaceChildren();$('source-card').replaceChildren();
 $('source-original').href=base+'/original';$('source-original').hidden=!data.version.is_active;
 if(!data.extraction){$('source-info').textContent=data.notice;$('source-text').textContent='';return;}
 const ex=data.extraction;$('source-info').textContent=[`Sürüm ${data.version.version_number} · SHA-256: ${data.version.sha256}`,ex.status_detail,...ex.quality_warnings].join('\n');
 function display(section,activeBtn){
 $('source-sections').querySelectorAll('button').forEach(b=>b.classList.toggle('active',b===activeBtn));
 $('source-section-title').textContent=section?section.title:'Tam kaynak metni';
 $('source-location').textContent=section?(section.page_start?`Sayfa ${section.page_start}–${section.page_end}`:'Fiziksel sayfa numarası yok / bilinmiyor')+' · '+section.section_path:'Normalize edilmiş kaynak metni';
 $('source-text').textContent=section?(ex.full_text.slice(section.char_start,section.char_end)||section.title):ex.full_text;
 $('source-card').replaceChildren();const card=section?hierarchy.section_profiles.find(p=>p.section_id===section.section_id):hierarchy.document_profiles[0];
 if(card){const heading=document.createElement('h3');heading.textContent='Anlam kartı';const status=document.createElement('p');status.textContent='Durum: '+({draft:'Taslak',model_generated:'Model üretimi',legacy_unverified:'Eski, doğrulanmamış kayıt'}[card.analysis_state]||card.analysis_state);const summary=document.createElement('p');summary.textContent=card.summary||card.overall_summary;$('source-card').append(heading,status,summary);}
 }
 const all=document.createElement('button');all.type='button';all.className='text-button';all.textContent='Tam kaynak metni';all.addEventListener('click',()=>display(null,all));$('source-sections').append(all);
 ex.sections.forEach(section=>{const button=document.createElement('button');button.type='button';button.className='text-button';button.textContent=section.section_path;button.addEventListener('click',()=>display(section,button));$('source-sections').append(button);});display(null,all);
 }catch(error){if(token===sourceRequest)$('source-info').textContent=error.message;}
}
function closeSourceDialog(){
 if($('source-dialog').open)$('source-dialog').close();
 sourceRequest++;
 activeSourceQuestionCtx=null;
 syncSourceQuestionBar();
}
$('source-close').addEventListener('click',closeSourceDialog);
$('source-dialog').addEventListener('close',()=>{activeSourceQuestionCtx=null;syncSourceQuestionBar();});
if($('source-select-for-question')){
 $('source-select-for-question').addEventListener('click',()=>{
  const ctx=activeSourceQuestionCtx;
  closeSourceDialog();
  if(ctx&&typeof ctx.onSelect==='function')ctx.onSelect();
 });
}
$('source-version').addEventListener('change',loadSourceVersion);

// Render a safe Markdown subset using DOM nodes only (no innerHTML).
function renderAnswer(value){
 const root=document.createElement('div');root.className='answer-content';
 const inline=(target,text)=>{
  const pattern=/(\[[^\]]+\]\(https?:\/\/[^)\s]+\)|\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)/g;
  for(const part of String(text).split(pattern)){
   if(!part)continue;
   const lm=part.match(/^\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)$/);
   if(lm){const a=document.createElement('a');a.href=lm[2];a.target='_blank';a.rel='noopener noreferrer';a.textContent=lm[1];target.append(a);}
   else if(part.startsWith('**')&&part.endsWith('**')&&part.length>4){const el=document.createElement('strong');el.textContent=part.slice(2,-2);target.append(el);}
   else if(part.startsWith('`')&&part.endsWith('`')&&part.length>2){const el=document.createElement('code');el.textContent=part.slice(1,-1);target.append(el);}
   else if(part.startsWith('*')&&part.endsWith('*')&&part.length>2){const el=document.createElement('em');el.textContent=part.slice(1,-1);target.append(el);}
   else target.append(document.createTextNode(part));
  }
 };
 const normalized=String(value).replace(/\r\n/g,'\n');
 const lines=normalized.split('\n');
 let list=null,inCode=false,codeLines=[],codeLanguage='';
 const appendFence=()=>{
  const body=codeLines.join('\n');
  const documentTitle=/^#{1,6}\s+.*(?:atama yaz[ıi]s[ıi]|görevlendirme yaz[ıi]s[ıi]|dilekçe|tutanak|sipariş listesi)/im;
  if(['markdown','md'].includes(codeLanguage)||(['','text','plaintext'].includes(codeLanguage)&&documentTitle.test(body.toLocaleLowerCase('tr-TR')))){
   const preview=renderAnswer(body);
   preview.classList.add('document-preview');
   root.append(preview);
  }else{
   const pre=document.createElement('pre'),code=document.createElement('code');
   code.textContent=body;pre.append(code);root.append(pre);
  }
 };
 const splitRow=row=>row.trim().replace(/^\|/,'').replace(/\|$/,'').split('|').map(c=>c.trim());
 const isTableSep=row=>{
  const s=(row||'').trim();if(!s.includes('|')&&!s.includes('-'))return false;
  const cells=splitRow(s);return cells.length>0&&cells.every(c=>/^:?-{2,}:?$/.test(c.replace(/\s+/g,'')));
 };
 for(let i=0;i<lines.length;i++){
  const line=lines[i],trimmed=line.trim();
  if(trimmed.startsWith('```')){
   list=null;
   if(!inCode){inCode=true;codeLines=[];codeLanguage=trimmed.slice(3).trim().toLowerCase();}
   else{appendFence();inCode=false;}
   continue;
  }
  if(inCode){codeLines.push(line);continue;}
  if(!trimmed){list=null;continue;}
  if(/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)){list=null;root.append(document.createElement('hr'));continue;}
  if(trimmed.includes('|')&&i+1<lines.length&&isTableSep(lines[i+1])){
   list=null;
   const headers=splitRow(trimmed);
   const wrap=document.createElement('div');wrap.className='table-wrap answer-table';
   const tbl=document.createElement('table'),thead=document.createElement('thead'),trh=document.createElement('tr');
   headers.forEach(h=>{const th=document.createElement('th');inline(th,h);trh.append(th);});
   thead.append(trh);tbl.append(thead);i++;
   const tbody=document.createElement('tbody');
   while(i+1<lines.length&&lines[i+1].trim()&&lines[i+1].includes('|')){
    i++;const cells=splitRow(lines[i]);const tr=document.createElement('tr');
    for(let c=0;c<headers.length;c++){
     const td=document.createElement('td');const rawCell=cells[c]||'';inline(td,rawCell);
     const low=rawCell.toLocaleLowerCase('tr-TR').trim();
     if(low==='-'||low==='—')td.className='cell-muted';
     else if(/(işten ayrılış|ayrıldı|pasif|hata|bozuk|iptal|reddedildi|uygunsuz|kritik|hayır)/.test(low))td.className='cell-bad';
     else if(/(beklemede|uyarı|eksik|kısmi|taslak|ocr)/.test(low))td.className='cell-warn';
     else if(/^(aktif|sağlıklı|tamamlandı|onaylandı|uygun|başarılı|evet|mevcut|işe giriş)/.test(low))td.className='cell-ok';
     tr.append(td);
    }
    tbody.append(tr);
   }
   tbl.append(tbody);wrap.append(tbl);root.append(wrap);continue;
  }
  const quote=line.match(/^>\s?(.*)$/);
  if(quote){list=null;const bq=document.createElement('blockquote');inline(bq,quote[1]);root.append(bq);continue;}
  const heading=line.match(/^(#{1,6})\s+(.+)$/),bullet=line.match(/^\s*(?:[-*•]|\d+[.)])\s+(.+)$/);
  if(bullet){const ordered=/^\s*\d/.test(line);if(!list||list.tagName!==(ordered?'OL':'UL')){list=document.createElement(ordered?'ol':'ul');root.append(list);}const li=document.createElement('li');inline(li,bullet[1]);list.append(li);continue;}
  list=null;const el=document.createElement(heading?(heading[1].length<=3?'h3':'h4'):'p');inline(el,heading?heading[2]:line);root.append(el);
 }
 if(inCode&&codeLines.length)appendFence();
 return root;
}
$('today-label').textContent=new Intl.DateTimeFormat('tr-TR',{day:'numeric',month:'long',year:'numeric'}).format(new Date());

