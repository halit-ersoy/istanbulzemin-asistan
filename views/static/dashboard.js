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
 activeSessionId: (()=>{try{return localStorage.getItem('iz_active_chat_id')||null;}catch{return null;}})(),
 sourceLimit: (()=>{try{const v=Number(localStorage.getItem('iz_source_limit')||8);return v>=1&&v<=50?v:8;}catch{return 8;}})()
};
function setActiveSessionId(id){
 state.activeSessionId=id||null;
 try{
  if(state.activeSessionId)localStorage.setItem('iz_active_chat_id',state.activeSessionId);
  else localStorage.removeItem('iz_active_chat_id');
 }catch{}
}
const titles = {
 overview:['Genel bakış','Arşiviniz, kontrolünüz altında.','Kurumsal belgelerinizi, araştırmalarınızı ve analiz süreçlerinizi tek merkezden yönetin.'],
 research:['Kaynak araştırma','Doğru bilgiye, kaynağından ulaşın.','Belge ve bölüm düzeyinde araştırma yapın; yanıtın kapsamını inceleyin.'],
 archive:['Belge arşivi','Kurumsal bilgi, düzenli bir arşiv.','Belgelerinizi tarayın, dosya sağlığını ve indeks durumunu takip edin.'],
 jobs:['Derin analiz','Analiz süreçleri kontrolünüzde.','Kalıcı iş kuyruğunu ve yerel modelin ilerlemesini izleyin.'],
 analytics:['Veri analizi','Sayısal sonuçlar, açık kaynaklar.','Hesaplamaları seçtiğiniz çalışma sayfası ve sütunla sınırlandırın.'],
 security:['Erişim ve gizlilik','Bilgiye kontrollü erişim.','Arşiv sınırları, yerel işleme ve bulut aktarım politikasını inceleyin.'],
 quality:['Kalite ve yedekleme','Güvenilirliğinizi ölçün ve koruyun.','Doğrulama durumunu takip edin ve katalog yedeği oluşturun.']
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
 return parts.length?`${m.name} (${parts.join(' · ')})`:m.name;
}
function syncModeAvailability(){
 const mode=$('query-mode')?$('query-mode').value:'assistant';
 const isLocalMode=mode==='assistant'||mode==='local'||mode==='research';
 const supportsSourceLimit=mode!=='research'&&mode!=='research_cloud';
 if($('local-model-select'))$('local-model-select').disabled=!isLocalMode;
 if($('think-toggle'))$('think-toggle').disabled=!isLocalMode;
 if($('source-limit-select'))$('source-limit-select').disabled=!supportsSourceLimit;
 if($('local-model-group'))$('local-model-group').classList.toggle('is-disabled',!isLocalMode);
 if($('think-group'))$('think-group').classList.toggle('is-disabled',!isLocalMode);
 if($('source-limit-group'))$('source-limit-group').classList.toggle('is-disabled',!supportsSourceLimit);
 if($('query-hint')){
  $('query-hint').textContent=isLocalMode
   ? 'Canlı akış her zaman açıktır · Yerel model, düşünme modu ve kaynak sayısı anında uygulanır.'
   : (mode==='search'
    ? 'Üç seviyeli doğrudan arşiv araması · Seçilen kaynak sayısı kadar eşleşen belge parçası listelenir.'
    : 'Bulut modu seçili · Yerel model ve düşünme anahtarı yalnızca yerel yöntemlerde geçerlidir.');
 }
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
  if(state.activeModel)select.value=state.activeModel;
 }
 if($('think-toggle'))$('think-toggle').checked=Boolean(state.thinkEnabled);
 if($('think-toggle-label'))$('think-toggle-label').textContent=state.thinkEnabled?'Açık · Derin Analiz':'Kapalı · Hızlı';
 if($('overview-think-status'))$('overview-think-status').textContent=state.thinkEnabled?'Açık (Derin akıl yürütme)':'Kapalı (Hızlı yanıt)';
 if($('topbar-model-text')){
  const mLabel=state.activeModel||'yerel model';
  $('topbar-model-text').textContent=`${mLabel} · Düşünme: ${state.thinkEnabled?'Açık':'Kapalı'}`;
 }
 if($('topbar-model-pill'))$('topbar-model-pill').dataset.think=state.thinkEnabled?'on':'off';
 syncModeAvailability();
 syncJobsModelUI(info,false);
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
async function applyLocalModelSettings({model, thinkEnabled}){
 const body={};
 if(model!==undefined)body.model=model;
 if(thinkEnabled!==undefined)body.think_enabled=Boolean(thinkEnabled);
 try{
  const res=await api('/api/models/local',body);
  syncLocalModelUI(res);
  if($('ollama-status'))$('ollama-status').textContent=res.ollama_online?`Bağlı (${res.active_model||'yerel'})`:`Çevrimdışı (${res.active_model||'yerel'})`;
  notice(res.message||`Yerel model güncellendi: ${res.active_model}`);
 }catch(error){
  notice(error.message,true);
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
function show(view){if(!titles[view])return;document.querySelectorAll('[data-panel]').forEach(x=>x.hidden=x.dataset.panel!==view);document.querySelectorAll('[data-view]').forEach(x=>{const active=x.dataset.view===view;x.classList.toggle('active',active);if(active)x.setAttribute('aria-current','page');else x.removeAttribute('aria-current');});const [crumb,title,description]=titles[view];$('breadcrumb').textContent=crumb;$('page-title').textContent=title;$('page-description').textContent=description;location.hash=view;}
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
function renderSources(sources){$('source-count').textContent=String(sources.length);$('sources').replaceChildren();if(!sources.length){$('sources').textContent='Bu yanıt için kaynak bulunamadı.';return;}sources.forEach((s,i)=>{const item=document.createElement('div');item.className='source-item';const title=document.createElement('strong');const kind=s.source_type==='web'?'[Web] ':'[Arşiv] ';title.textContent=`${i+1}. ${kind}${s.file_name||s.title||'Kaynak'}`;const location=document.createElement('p');location.textContent=[s.page_number?`Sayfa ${s.page_number}`:'',s.section_title||s.title||'',s.cell_address?`Hücre ${s.cell_address}`:'',s.chunk_index!=null?`Parça ${s.chunk_index}`:'',s.version_id!=null?`Sürüm #${s.version_id}`:'',s.sha256?`SHA ${String(s.sha256).slice(0,8)}`:''].filter(Boolean).join(' · ')||'Konum bilgisi verilmedi';const path=document.createElement('p');path.textContent=s.file_path||s.url||'';item.append(title,location,path);if(s.doc_id){const open=document.createElement('button');open.type='button';open.className='text-button';open.textContent='Kaynağı incele ↗';open.addEventListener('click',()=>openSource(s.doc_id,s.version_id!=null?s.version_id:null));item.append(open);}else if(s.url&&/^https?:\/\//i.test(s.url)){const link=document.createElement('a');link.className='text-button';link.href=s.url;link.target='_blank';link.rel='noopener noreferrer';link.textContent='Web sayfasını aç ↗';item.append(link);}$('sources').append(item);});}
async function streamNdjson(path,body,onEvent){
 const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 if(!response.ok){let msg='Akış başlatılamadı.';try{const d=await response.json();msg=d.detail||d.error||msg;}catch{}throw new Error(msg);}
 if(!response.body){const text=await response.text();for(const line of text.split('\n')){if(line.trim())onEvent(JSON.parse(line));}return;}
 const reader=response.body.getReader(),decoder=new TextDecoder('utf-8');let buf='';
 while(true){
  const {value,done}=await reader.read();
  if(value)buf+=decoder.decode(value,{stream:true});
  const lines=buf.split('\n');buf=lines.pop()||'';
  for(const line of lines){const s=line.trim();if(s){try{onEvent(JSON.parse(s));}catch{}}}
  if(done)break;
 }
 if(buf.trim()){try{onEvent(JSON.parse(buf.trim()));}catch{}}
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
function createEmptyStateEl(){
 const wrap=document.createElement('div');wrap.className='empty-state';
 const mark=document.createElement('span');mark.className='empty-mark';mark.setAttribute('aria-hidden','true');mark.textContent='↗';
 const h3=document.createElement('h3');h3.textContent='Bir soru veya görevle başlayın.';
 const p=document.createElement('p');p.textContent='Tüm sohbetleriniz otomatik kaydedilir. Soldaki listeden geçmiş konuşmalara geçebilir veya aynı sohbette devam sorusu sorabilirsiniz.';
 wrap.append(mark,h3,p);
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
   if(exists)await openChatSession(state.activeSessionId);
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
async function openChatSession(sessionId){
 if(state.chatBusy){notice('Yanıt tamamlanırken sohbet değiştirilemez.',true);return;}
 try{
  const session=await api(`/api/chats/${encodeURIComponent(sessionId)}`);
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
      sources:cites,
      notes:m.notes||[],
      thinking:m.thinking||'',
      executedScripts:m.executed_scripts||[],
      fileExports:m.file_exports||[],
      status:m.status||'completed',
      coverage:m.coverage||{},
      calculations:m.calculations||[],
      warnings:m.warnings||[],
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
function renderCompletedAnswer({question,answer,meta,sources,notes,thinking,executedScripts,pdfExport,fileExports,status='completed',coverage={},calculations=[],warnings=[],createdAt,target,updateSources=true}){
 const host=target||$('answer');
 const frag=document.createDocumentFragment();
 const normStatus=String(status||'completed').toLowerCase();
 const canExport=normStatus!=='failed'&&normStatus!=='cancelled';
 const taskId=(coverage&&coverage.task_id)||null;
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
 if(coverage&&coverage.knowledge_type){
  const scPill=document.createElement('span');scPill.className='status-pill scope-pill';scPill.textContent=scopeMap[coverage.knowledge_type]||coverage.knowledge_type;
  badges.append(scPill);
 }
 label.append(left,badges);
 frag.append(label);

 // 1. Kısa Cevap / Ana Yanıt
 const shortSec=document.createElement('section');shortSec.className='answer-section answer-section-primary';
 shortSec.append(renderAnswer(answer||'Yanıt içeriği boş.'));
 frag.append(shortSec);

 // 2. Kanıtlar (İddialarla eşleşen kaynak bağlantıları)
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

 // 5. İşlemler (Yalnızca doğrulanmış / başarısız olmayan çıktılar için)
 const pdfHolder=document.createElement('div');
 const rawExports=Array.isArray(fileExports)&&fileExports.length?fileExports:(pdfExport&&pdfExport.download_url?[pdfExport]:[]);
 const verifiedExports=canExport?rawExports.filter(f=>f&&f.download_url&&(!f.validation||f.validation.valid!==false)):[];
 verifiedExports.forEach(f=>pdfHolder.append(buildPdfBanner(f)));
 frag.append(pdfHolder);

 if(answer){
  const actions=document.createElement('div');actions.className='answer-actions';
  const firstArchive=Array.isArray(sources)?sources.find(s=>s&&s.doc_id):null;
  if(firstArchive){
   const btnOpenSrc=document.createElement('button');btnOpenSrc.type='button';btnOpenSrc.className='button secondary';btnOpenSrc.textContent='Kaynağı Aç';
   btnOpenSrc.addEventListener('click',()=>openSource(firstArchive.doc_id,firstArchive.version_id!=null?firstArchive.version_id:null));
   actions.append(btnOpenSrc);
  }
  if(canExport){
   const btnPdf=document.createElement('button');btnPdf.type='button';btnPdf.className='button secondary';btnPdf.textContent='PDF İndir';
   const btnExcel=document.createElement('button');btnExcel.type='button';btnExcel.className='button secondary';btnExcel.textContent='Excel İndir';
   const btnDesktop=document.createElement('button');btnDesktop.type='button';btnDesktop.className='button secondary';btnDesktop.textContent='Masaüstüne Kaydet';
   const pdfTitle=(question||($('active-chat-title')&&$('active-chat-title').textContent)||'Araştırma Yanıtı').slice(0,80);
   const runPdf=async saveDesktop=>{
    btnPdf.disabled=true;btnDesktop.disabled=true;
    try{
     const res=await api('/api/export/pdf',{title:pdfTitle,markdown_text:answer,save_to_desktop:saveDesktop,status:normStatus,warnings:cleanWarnings,coverage:coverage||null,calculations:Array.isArray(calculations)?calculations:[],citations:Array.isArray(sources)?sources:[],task_id:taskId});
     pdfHolder.replaceChildren(buildPdfBanner(res));
     if(!saveDesktop){const a=document.createElement('a');a.href=res.download_url;a.download=res.file_name;a.click();}
     else notice(`PDF masaüstüne kaydedildi: ${res.desktop_path}`);
    }catch(err){notice(err.message,true);}finally{btnPdf.disabled=false;btnDesktop.disabled=false;}
   };
   const runExcel=async()=>{
    btnExcel.disabled=true;
    try{
     const res=await api('/api/export/excel',{title:pdfTitle,status:normStatus,warnings:cleanWarnings,coverage:coverage||null,calculations:Array.isArray(calculations)?calculations:[],citations:Array.isArray(sources)?sources:[],task_id:taskId});
     pdfHolder.replaceChildren(buildPdfBanner(res));
     const a=document.createElement('a');a.href=res.download_url;a.download=res.file_name;a.click();
    }catch(err){notice(err.message,true);}finally{btnExcel.disabled=false;}
   };
   btnPdf.addEventListener('click',()=>runPdf(false));
   btnExcel.addEventListener('click',runExcel);
   btnDesktop.addEventListener('click',()=>runPdf(true));
   actions.append(btnPdf,btnExcel,btnDesktop);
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
 state.chatBusy=true;button.disabled=true;
 const mode=$('query-mode').value;
 const selectedModel=($('local-model-select')&&$('local-model-select').value)||state.activeModel||null;
 const selectedThink=$('think-toggle')?Boolean($('think-toggle').checked):state.thinkEnabled;
 const selectedTopK=Math.max(1,Math.min(50,Number(($('source-limit-select')&&$('source-limit-select').value)||state.sourceLimit||8)));
 const isLocalMode=mode==='assistant'||mode==='local'||mode==='research';
 const providerNames={local_qwen3:'Yerel model',cloud_gemini:'Bulut modeli (Gemini)',cloud_antigravity_cli:'Antigravity CLI',python_analytics:'Kaynak hücrelerle hesaplama',research_agent:'Kaynak araştırması',deterministic_analytics:'Kesin tablo analizi',knowledge_graph:'Bilgi grafı',extractive_fallback:'Model yanıtı alınamadı · Kaynak alıntıları',none:'Yeterli kanıt bulunamadı'};
 const thread=$('chat-thread'),ans=$('answer');
 let turnBox=null;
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
  if(mode==='search'){
   turnBox.textContent='Arşiv aranıyor…';
   const data=await api('/api/search/multi-level',{query:q,top_k:selectedTopK,max_per_document:3,session_id:state.activeSessionId});
   const answer=data.length?data.map((h,i)=>`### [${i+1}] ${h.title||h.file_name}\n${h.content}`).join('\n\n'):'İlgili kaynak bulunamadı.';
   renderCompletedAnswer({question:q,answer,meta:'Üç seviyeli arama · Model yanıtı üretilmedi',sources:data,notes:[],status:data.length?'completed':'partial',coverage:{knowledge_type:'archive',sources_count:data.length},createdAt:new Date().toISOString(),target:turnBox});
  }else{
   const isAssistant=mode==='assistant'||mode==='assistant_cloud';
   const isResearch=mode==='research'||mode==='research_cloud';
   const endpoint=isAssistant?'/api/assistant/stream':(isResearch?'/api/research/stream':'/api/query/stream');
   const localFields=isLocalMode?{local_model:selectedModel,think_mode:selectedThink}:{};
   const payload=isAssistant
    ?{question:q,prefer_cloud:mode==='assistant_cloud',allow_web_search:true,allow_archive_search:true,export_pdf:false,save_to_desktop:false,archive_top_k:selectedTopK,session_id:state.activeSessionId,...localFields}
    :(isResearch?{query:q,max_steps:5,prefer_cloud:mode==='research_cloud',session_id:state.activeSessionId,...localFields}:{question:q,top_k:selectedTopK,prefer_cloud:mode==='cloud',session_id:state.activeSessionId,...localFields});
   const statusBar=document.createElement('div');statusBar.className='stream-status';
   const spinner=document.createElement('span');spinner.className='loading-mark';spinner.setAttribute('aria-hidden','true');
   const statusText=document.createElement('span');statusText.textContent=isAssistant?'Otonom asistan başlatılıyor…':(isResearch?'Planlı araştırma başlatılıyor…':'Arşiv araştırılıyor…');
   const draftBadge=document.createElement('span');draftBadge.className='draft-badge';draftBadge.textContent='Taslak yanıt üretiliyor (henüz doğrulanmadı)';
   statusBar.append(spinner,statusText,draftBadge);
   const metaBar=document.createElement('div');metaBar.className='meta';metaBar.hidden=true;
   const thinkDet=buildDetailsBlock('Düşünme süreci (canlı)','',true);thinkDet.classList.add('think-live');thinkDet.hidden=true;
   const thinkPre=thinkDet.querySelector('pre');
   const liveBody=document.createElement('div');liveBody.className='answer-content';
   turnBox.replaceChildren(statusBar,metaBar,thinkDet,liveBody);
   let streamedText='',streamedThink='',donePayload=null,lastRenderAt=0,ctxInfo=null,metaModel=null,metaThink=null;
   const flushPreview=(force=false)=>{
    const now=Date.now();if(!force&&now-lastRenderAt<70)return;lastRenderAt=now;
    if(streamedText)liveBody.replaceChildren(renderAnswer(streamedText));
   };
   await streamNdjson(endpoint,payload,ev=>{
    if(ev.type==='session'&&ev.session_id){
     setActiveSessionId(ev.session_id);
     if(ev.title&&$('active-chat-title'))$('active-chat-title').textContent=ev.title;
     if($('rename-chat-btn'))$('rename-chat-btn').hidden=false;
    }
    else if(ev.type==='status'){statusText.textContent=ev.message||statusText.textContent;}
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
    else if(ev.type==='sources'){renderSources(ev.sources||[]);}
    else if(ev.type==='thinking'){if(thinkDet.hidden){thinkDet.hidden=false;thinkDet.open=true;}streamedThink+=ev.delta||'';thinkPre.textContent=streamedThink;thinkPre.scrollTop=thinkPre.scrollHeight;}
    else if(ev.type==='token'){streamedText+=ev.delta||'';flushPreview(false);}
    else if(ev.type==='done'){donePayload=ev.payload||{};}
   });
   flushPreview(true);
   if(donePayload){
    if(isResearch){
     renderCompletedAnswer({question:q,answer:donePayload.final_synthesis,meta:`Planlı araştırma (${donePayload.strategy||mode}) · ${donePayload.total_steps} adım`,sources:donePayload.sources_cited||[],notes:donePayload.unresolved_questions||[],status:donePayload.status||'completed',coverage:donePayload.coverage||{},calculations:donePayload.calculations||[],warnings:donePayload.warnings||[],createdAt:new Date().toISOString(),target:turnBox});
    }else{
     const baseProvider=providerNames[donePayload.provider_used]||donePayload.provider_used||'yerel';
     const baseMeta=isAssistant?`Akıllı Asistan · ${metaModel||baseProvider}`:(donePayload.provider_used==='local_qwen3'&&metaModel?`Yerel (${metaModel})`:baseProvider);
     const metaParts=[baseMeta];
     if(typeof metaThink==='boolean')metaParts.push(`Düşünme: ${metaThink?'Açık':'Kapalı'}`);
     if(ctxInfo)metaParts.push(ctxInfo);
     renderCompletedAnswer({question:q,answer:donePayload.answer_text||streamedText,meta:metaParts.join(' · '),sources:donePayload.citations||[],notes:donePayload.security_notes||[],thinking:donePayload.thinking||streamedThink,executedScripts:donePayload.executed_scripts||[],pdfExport:donePayload.pdf_export,fileExports:donePayload.file_exports||[],status:donePayload.status||'completed',coverage:donePayload.coverage||{},calculations:donePayload.calculations||[],warnings:donePayload.warnings||[],createdAt:new Date().toISOString(),target:turnBox});
    }
   }else{
    renderCompletedAnswer({question:q,answer:streamedText||'Sunucu akışı tamamlanamadı.',meta:'Kesilmiş akış (doğrulanmadı)',sources:[],notes:[],thinking:streamedThink,status:'partial',warnings:['Akış tamamlandı sinyali alınmadan sona erdi; yanıt doğrulanmamış olabilir.'],createdAt:new Date().toISOString(),target:turnBox});
   }
  }
  await loadChatSessions();
  const activeMeta=state.chatSessions.find(s=>s.id===state.activeSessionId);
  if(activeMeta)updateChatHeader(activeMeta);
 }catch(error){
  if(turnBox)turnBox.textContent='İşlem tamamlanamadı: '+error.message;
  else ans.textContent='İşlem tamamlanamadı: '+error.message;
  renderSources([]);
  await loadChatSessions().catch(()=>{});
 }finally{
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
if($('new-chat-btn'))$('new-chat-btn').addEventListener('click',()=>startNewChat({focus:true}));
if($('chat-filter'))$('chat-filter').addEventListener('input',renderChatSessionsList);
if($('rename-chat-btn'))$('rename-chat-btn').addEventListener('click',renameActiveChat);
if($('query-mode'))$('query-mode').addEventListener('change',syncModeAvailability);
if($('local-model-select'))$('local-model-select').addEventListener('change',()=>applyLocalModelSettings({model:$('local-model-select').value}));
if($('think-toggle'))$('think-toggle').addEventListener('change',()=>applyLocalModelSettings({thinkEnabled:$('think-toggle').checked}));
if($('source-limit-select')){$('source-limit-select').value=String(state.sourceLimit||8);$('source-limit-select').addEventListener('change',()=>{const v=Math.max(1,Math.min(50,Number($('source-limit-select').value)||8));state.sourceLimit=v;try{localStorage.setItem('iz_source_limit',String(v));}catch{}});}
$('query').addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.key==='Enter'){e.preventDefault();$('query-form').requestSubmit();}});
$('doc-filter').addEventListener('input',()=>{state.page=0;renderDocuments();});$('problem-only').addEventListener('change',()=>{state.page=0;renderDocuments();});$('prev-page').addEventListener('click',()=>{state.page--;renderDocuments();});$('next-page').addEventListener('click',()=>{state.page++;renderDocuments();});
$('analysis-doc').addEventListener('change',()=>{$('analysis-sheet').value='';loadAnalyticsTables($('analysis-doc').value);});
$('analysis-sheet').addEventListener('input',updateColumnHints);
$('scan-form').addEventListener('submit',e=>runForm(e,async()=>{$('scan-result').textContent='Tarama sürüyor; sonuç bekleniyor…';try{const result=await api('/api/scan',{directories:[$('scan-path').value.trim()]});$('scan-result').textContent=`Tarama tamamlandı. ${number(result.total_files)} dosya incelendi.`;await refresh();}catch(error){$('scan-result').textContent='Tarama tamamlanamadı.';throw error;}}));
if($('jobs-model-select'))$('jobs-model-select').addEventListener('change',()=>applyJobsModelSettings({model:$('jobs-model-select').value}));
if($('jobs-think-toggle'))$('jobs-think-toggle').addEventListener('change',()=>applyJobsModelSettings({thinkEnabled:$('jobs-think-toggle').checked}));
document.querySelectorAll('[data-job]').forEach(b=>b.addEventListener('click',async()=>{b.disabled=true;try{const payload=b.dataset.job==='start'?{model:($('jobs-model-select')&&$('jobs-model-select').value)||undefined,think_enabled:$('jobs-think-toggle')?Boolean($('jobs-think-toggle').checked):undefined}:{};const result=await api('/api/jobs/'+b.dataset.job,payload);notice(result.message||'İşlem tamamlandı.');await refreshJobs();}catch(error){notice(error.message,true);}finally{b.disabled=false;}}));
$('analytics-form').addEventListener('submit',e=>runForm(e,async()=>{const data=await api('/api/analytics/calculate',{doc_id:Number($('analysis-doc').value),target_column:$('analysis-column').value.trim(),sheet_name:$('analysis-sheet').value.trim()||null,operation:$('analysis-operation').value});$('analysis-result').textContent=`Sonuç: ${number(data.result_value)} ${data.currency_or_unit||''}\nKatkı veren kayıt: ${number(data.row_count)}\n\n`+(data.contributing_cells||[]).map(c=>`${c.file_name} · ${c.sheet_name}!${c.cell_address}: ${c.raw_value}`).join('\n');}));
$('pii-form').addEventListener('submit',e=>runForm(e,async()=>{const data=await api('/api/security/mask-pii',{text:$('pii-text').value});$('pii-result').textContent=data.masked_text;}));
$('backup-form').addEventListener('submit',e=>runForm(e,async()=>{const bdir=$('backup-path').value.trim();const data=await api('/api/backup/create',{backup_dir:bdir});$('backup-result').textContent=`Yedek oluşturuldu: ${data.snapshot_id}\nBelge: ${number(data.total_documents)} · Parça: ${number(data.total_chunks)} · İlişki: ${number(data.total_relations)}`;if($('backup-manifest-path'))$('backup-manifest-path').value=bdir.replace(/[\\/]+$/,'')+'/'+data.snapshot_id+'/manifest.json';}));
if($('backup-verify-form'))$('backup-verify-form').addEventListener('submit',e=>runForm(e,async()=>{const mpath=$('backup-manifest-path').value.trim();const data=await api('/api/backup/verify',{manifest_path:mpath});$('backup-result').textContent=`Doğrulama: ${data.valid?'GEÇERLİ':'GEÇERSİZ'}\n${data.message||''}`;}));
show(location.hash.slice(1)||'overview');refresh();loadChatSessions({restoreActive:true});setInterval(()=>{if(!document.hidden)refreshJobs().catch(error=>{$('job-result').textContent='Kuyruk durumu alınamadı: '+error.message;});},8000);


let sourceDocumentId=null,sourceRequest=0;
async function openSource(docId,preferredVersionId=null){
 sourceDocumentId=docId;const token=++sourceRequest;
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
$('source-close').addEventListener('click',()=>{$('source-dialog').close();sourceRequest++;});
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
 let normalized=String(value).replace(/\r\n/g,'\n');
 const trimmedAll=normalized.trim();
 if(/^```(?:markdown|md)\s*\n/i.test(trimmedAll)){
  normalized=trimmedAll.replace(/^```(?:markdown|md)\s*\n/i,'').replace(/\n```\s*$/,'');
 }
 const lines=normalized.split('\n');
 let list=null,inCode=false,codeLines=[];
 const splitRow=row=>row.trim().replace(/^\|/,'').replace(/\|$/,'').split('|').map(c=>c.trim());
 const isTableSep=row=>{
  const s=(row||'').trim();if(!s.includes('|')&&!s.includes('-'))return false;
  const cells=splitRow(s);return cells.length>0&&cells.every(c=>/^:?-{2,}:?$/.test(c.replace(/\s+/g,'')));
 };
 for(let i=0;i<lines.length;i++){
  const line=lines[i],trimmed=line.trim();
  if(trimmed.startsWith('```')){
   list=null;
   if(!inCode){inCode=true;codeLines=[];}
   else{const pre=document.createElement('pre'),code=document.createElement('code');code.textContent=codeLines.join('\n');pre.append(code);root.append(pre);inCode=false;}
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
 if(inCode&&codeLines.length){const pre=document.createElement('pre'),code=document.createElement('code');code.textContent=codeLines.join('\n');pre.append(code);root.append(pre);}
 return root;
}
$('today-label').textContent=new Intl.DateTimeFormat('tr-TR',{day:'numeric',month:'long',year:'numeric'}).format(new Date());
document.querySelectorAll('[data-prompt]').forEach(button=>button.addEventListener('click',()=>{$('query').value=button.dataset.prompt;$('query-mode').value=button.dataset.mode||'assistant';syncModeAvailability();$('query').focus();}));

