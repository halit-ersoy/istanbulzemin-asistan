'use strict';
const $ = id => document.getElementById(id);
const number = value => value == null ? '—' : Number(value).toLocaleString('tr-TR');
const state = {
 documents: [],
 page: 0,
 busy: false,
 chatBusy: false,
 thinkEnabled: false,
 chatThinkPreference: (()=>{try{const value=localStorage.getItem('iz_chat_think');return value===null?null:value==='true';}catch{return null;}})(),
 deepModel: '',
 deepThinkEnabled: false,
 sharedModels: [],
 apiModels: [],
 defaultApiModel: '',
 chatSessions: [],
 orgProfiles: [],
 activeTaskId: null,
 activePftTaskId: null,
 activeResumingTaskIds: new Set(),
 activeAbortController: null,
 pendingCancelPromise: null,
 cancelPreviousOnSessionId: null,
 pageUnloading: false,
 activeSessionId: (()=>{try{return localStorage.getItem('iz_active_chat_id')||null;}catch{return null;}})(),
 modelChoice: (()=>{try{return localStorage.getItem('iz_chat_model')||'';}catch{return '';}})(),
 cloudInfo: null,
 uiTheme: (()=>{try{return localStorage.getItem('iz_ui_theme')||'obsidian';}catch{return 'obsidian';}})(),
 activeThinkingTarget: null,
 cloudPickerSaving: false,
 attachedFiles: [],
 auth: {
  auth_enforced: true,
  authenticated: false,
  user: null,
  permissions: {
   can_chat: true,
   can_upload_attachments: true,
   can_access_archive: false,
   can_manage_models: false,
   can_manage_users: false,
   can_view_all_chats: false,
   can_stop_server: false,
   is_admin: false,
   is_authenticated: false
  }
 },
 activeInspectionSession: null,
 adminUsers: [],
 adminChats: []
};
const voiceState = {
 tts: { state: 'missing', message: 'Sesli okuma modeli henüz indirilmedi · ~34 MB', installed: false, packages_ready: true, voice_gender: 'female', backend: 'ema' },
 stt: { state: 'missing', message: 'Dikte modeli henüz indirilmedi · ~68 MB', installed: false, packages_ready: true },
 ttsVoice: (() => { try { return localStorage.getItem('iz_tts_voice') === 'male' ? 'male' : 'female'; } catch { return 'female'; } })(),
 pollTimer: null,
 audioContext: null,
 audioUrl: '',
 playback: null,
 dictation: null
};
const UI_THEMES={
 obsidian:{id:'obsidian',label:'Saf Siyah',themeColor:'#060709'},
 cosmic:{id:'cosmic',label:'Kozmik Mavi',themeColor:'#090911'},
 emerald:{id:'emerald',label:'Zümrüt Saha',themeColor:'#060e0c'},
 amber:{id:'amber',label:'Altın Toprak',themeColor:'#0d0a08'},
 crimson:{id:'crimson',label:'Yakut Kuvars',themeColor:'#0f070a'},
 daylight:{id:'daylight',label:'Aydınlık',themeColor:'#f2f5f9'}
};
const THEME_ORDER=['obsidian','cosmic','emerald','amber','crimson','daylight'];
function applyUiTheme(themeName){
 const key=String(themeName||'').trim().toLowerCase();
 const theme=Object.prototype.hasOwnProperty.call(UI_THEMES,key)?key:'obsidian';
 const meta=UI_THEMES[theme];
 state.uiTheme=theme;
 document.body.dataset.theme=theme;
 document.documentElement.dataset.theme=theme;
 const themeMeta=document.querySelector('meta[name="theme-color"]');
 if(themeMeta)themeMeta.setAttribute('content',meta.themeColor);
 const lbl=$('theme-current-label');
 if(lbl)lbl.textContent=meta.label;
 try{localStorage.setItem('iz_ui_theme',theme);}catch{}
}
applyUiTheme(state.uiTheme);
const PENDING_PFT_STORAGE_KEY='iz_active_pft_task';
function savePendingPftTask(info){
 if(!info||!info.taskId)return;
 try{
  localStorage.setItem(PENDING_PFT_STORAGE_KEY,JSON.stringify({
   taskId:String(info.taskId),
   sessionId:info.sessionId?String(info.sessionId):null,
   question:info.question?String(info.question):'',
   updatedAt:Date.now()
  }));
 }catch{}
}
function loadPendingPftTask(){
 try{
  const raw=localStorage.getItem(PENDING_PFT_STORAGE_KEY);
  if(!raw)return null;
  const parsed=JSON.parse(raw);
  if(!parsed||!parsed.taskId)return null;
  return parsed;
 }catch{return null;}
}
function clearPendingPftTask(taskId=null){
 try{
  if(taskId){
   const cur=loadPendingPftTask();
   if(cur&&String(cur.taskId)!==String(taskId))return;
  }
  localStorage.removeItem(PENDING_PFT_STORAGE_KEY);
 }catch{}
}
window.addEventListener('pagehide',()=>{
 state.pageUnloading=true;
 if(!state.chatBusy)return;
 if(state.activePftTaskId){
  savePendingPftTask({taskId:state.activePftTaskId,sessionId:state.activeSessionId,question:''});
 }else{
  if(state.activeTaskId){
   try{fetch(`/api/tasks/${encodeURIComponent(state.activeTaskId)}/cancel`,{method:'POST',keepalive:true}).catch(()=>{});}catch{}
  }
  if(state.activeSessionId){
   try{fetch(`/api/chats/${encodeURIComponent(state.activeSessionId)}/cancel`,{method:'POST',keepalive:true}).catch(()=>{});}catch{}
  }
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
 research:['Sohbet','Kaynak araştırma','Belge ve bölüm düzeyinde araştırma yapın; yanıtın kapsamını inceleyin.'],
 archive:['Belgeler','Belge arşivi','Bir klasörü arşive ekleyin veya kayıtlı belgelerinizi bulun.'],
 'archive-ops':['Arşiv işlemleri','Arşiv işlemleri','Yeni ve güncellenen belgelerin durumunu izleyin.'],
 jobs:['Derin analiz','Derin analiz','Belgelerin hazırlanmasını başlatın veya ilerlemeyi takip edin.'],
 analytics:['Veri analizi','Veri analizi','Hesaplamaları seçtiğiniz çalışma sayfası ve sütunla sınırlandırın.'],
 mail:['E-posta Asistanı','Otomatik E-posta Asistanı','Gelen mailleri belge arşivi ve yazışma belleğiyle yanıtlayın veya otomatik modda çalıştırın.'],
 vault:['Şifre Yöneticisi','Şifre Yöneticisi','Kişisel, ortak ve belge şifrelerini şifreli kasada saklayın ve asistandan sorgulayın.'],
 hardware:['Donanım ve birimler','Donanım taraması ve işlem birimleri','Sistem kaynaklarını tarayın ve her işlem için CPU veya GPU birimini ayrı ayrı seçin.'],
 security:['Erişim ve gizlilik','Erişim ve gizlilik','Arşiv sınırları, yerel işleme ve bulut aktarım politikasını inceleyin.'],
 quality:['Kalite ve yedekleme','Kalite ve yedekleme','Doğrulama durumunu takip edin ve katalog yedeği oluşturun.']
};
function userFacingIssue(value){
 const message=String(value || '');
 const diagnostic=message.match(/Traceback|OperationalError|PermissionError|returncode\s*=|HTTPException|TypeError:|Failed to fetch/i);
 if(!diagnostic)return message;
 console.debug('[Asistan] İşlem hatası', {kind:diagnostic[0]});
 return /fetch/i.test(diagnostic[0])?'Sunucuya ulaşılamadı. Bağlantınızı kontrol edip yeniden deneyin.':'İşlem tamamlanamadı. Yeniden deneyebilirsiniz.';
}
function notice(message, error=false){
 const el=$('notice');
 if(!el)return;
 if(!error){
  el.textContent='';
  el.className='notice';
  el.hidden=true;
  return;
 }
 el.textContent=userFacingIssue(message);
 el.className='notice error';
 el.hidden=false;
}
function formatFileSizeTr(bytes){
 const n=Number(bytes||0);
 if(!n||n<0)return '0 B';
 if(n<1024)return `${n} B`;
 if(n<1024*1024)return `${(n/1024).toFixed(1)} KB`;
 return `${(n/(1024*1024)).toFixed(1)} MB`;
}
function formatFileExtBadge(fileName,ext){
 const raw=String(ext||'').replace(/^\./,'')||(String(fileName||'').includes('.')?String(fileName).split('.').pop():'');
 const clean=raw.replace(/[^a-zA-Z0-9]/g,'').slice(0,5).toUpperCase();
 return clean||'DOSYA';
}
function closeAttachPopover(){
 const pop=$('composer-attach-popover'),trig=$('composer-attach-trigger');
 if(pop)pop.hidden=true;
 if(trig)trig.setAttribute('aria-expanded','false');
}
function openAttachPopover(){
 closeModelPicker();
 closeAllChatSessionMenus();
 const pop=$('composer-attach-popover'),trig=$('composer-attach-trigger');
 if(!pop||!trig)return;
 pop.hidden=false;
 trig.setAttribute('aria-expanded','true');
}
function toggleAttachPopover(){
 const pop=$('composer-attach-popover');
 if(!pop)return;
 if(pop.hidden)openAttachPopover();
 else closeAttachPopover();
}
function renderComposerAttachments(){
 const host=$('composer-attachments'),queryForm=$('query-form');
 if(!host)return;
 const files=Array.isArray(state.attachedFiles)?state.attachedFiles:[];
 host.replaceChildren();
 if(!files.length){
  host.hidden=true;
  if(queryForm)queryForm.classList.remove('has-attachments');
  return;
 }
 host.hidden=false;
 if(queryForm)queryForm.classList.add('has-attachments');
 files.forEach(item=>{
  const chip=document.createElement('div');
  chip.className='composer-att-chip'+(item.status==='uploading'?' is-uploading':'')+(item.status==='error'?' is-error':'');
  const badge=document.createElement('span');
  badge.className='composer-att-ext';
  badge.textContent=formatFileExtBadge(item.file_name,item.extension);
  const info=document.createElement('span');
  info.className='composer-att-info';
  const name=document.createElement('strong');
  name.className='composer-att-name';
  name.textContent=item.file_name||'Dosya';
  name.title=item.file_name||'Dosya';
  const meta=document.createElement('small');
  meta.className='composer-att-meta';
  if(item.status==='uploading')meta.textContent='Yükleniyor…';
  else if(item.status==='error')meta.textContent=item.error||'Yüklenemedi';
  else meta.textContent=formatFileSizeTr(item.size_bytes);
  info.append(name,meta);
  const rmBtn=document.createElement('button');
  rmBtn.type='button';
  rmBtn.className='composer-att-remove';
  rmBtn.title='Dosyayı kaldır';
  rmBtn.setAttribute('aria-label',`${item.file_name||'Dosya'} ekini kaldır`);
  rmBtn.append(createSvgIcon('M18 6L6 18M6 6l12 12','0 0 24 24',13));
  rmBtn.addEventListener('click',()=>{
   state.attachedFiles=(state.attachedFiles||[]).filter(f=>f.localId!==item.localId);
   renderComposerAttachments();
   updateComposerSubmitState();
  });
  chip.append(badge,info,rmBtn);
  host.append(chip);
 });
}
let localAttachSeq=0;
async function uploadChatFiles(fileList){
 if(state.activeInspectionSession&&state.activeInspectionSession.is_read_only){
  notice('Yönetici inceleme modunda dosya yüklenemez.',true);
  return;
 }
 const incoming=Array.from(fileList||[]).filter(Boolean);
 if(!incoming.length)return;
 for(const file of incoming){
  localAttachSeq+=1;
  const entry={
   localId:`att_${Date.now()}_${localAttachSeq}`,
   attachment_id:null,
   file_name:file.name||'dosya',
   extension:'',
   size_bytes:Number(file.size||0),
   mime_type:file.type||'',
   status:'uploading',
   error:''
  };
  state.attachedFiles.push(entry);
  renderComposerAttachments();
  updateComposerSubmitState();
  try{
   const qs=new URLSearchParams({file_name:entry.file_name});
   if(state.activeSessionId)qs.set('session_id',state.activeSessionId);
   const resp=await fetch(`/api/chats/attachments?${qs.toString()}`,{
    method:'POST',
    headers:{
     'X-File-Name':encodeURIComponent(entry.file_name),
     'Content-Type':file.type||'application/octet-stream'
    },
    body:file
   });
   const data=await resp.json().catch(()=>({}));
   if(!resp.ok){
    throw new Error(data.detail||data.message||'Dosya yüklenemedi.');
   }
   entry.attachment_id=data.attachment_id||data.id||null;
   entry.file_name=data.file_name||entry.file_name;
   entry.extension=data.extension||'';
   entry.size_bytes=data.size_bytes!=null?data.size_bytes:entry.size_bytes;
   entry.mime_type=data.mime_type||entry.mime_type;
   entry.status=entry.attachment_id?'ready':'error';
   if(!entry.attachment_id)entry.error='Dosya kimliği alınamadı.';
  }catch(error){
   entry.status='error';
   entry.error=userFacingIssue(error&&error.message?error.message:'Yükleme hatası');
   notice(`${entry.file_name}: ${entry.error}`,true);
  }finally{
   renderComposerAttachments();
   updateComposerSubmitState();
  }
 }
}
 function updateComposerSubmitState(){
 const queryInput=$('query'),queryForm=$('query-form'),submitBtn=$('query-submit-btn');
 const attachTrigger=$('composer-attach-trigger'),thinkToggle=$('chat-think-toggle'),micBtn=$('voice-mic-btn');
 if(!queryInput||!queryForm)return;
 const isReadOnly=Boolean(state.activeInspectionSession&&state.activeInspectionSession.is_read_only);
 queryInput.disabled=isReadOnly;
 if(attachTrigger)attachTrigger.disabled=isReadOnly;
 if(thinkToggle&&isReadOnly)thinkToggle.disabled=true;
 if(micBtn){
  const isRec=typeof voiceState!=='undefined'&&Boolean(voiceState.dictation);
  const sttBusy=typeof voiceState!=='undefined'&&['downloading','loading'].includes(String(voiceState.stt?.state||''));
  micBtn.disabled=Boolean(isReadOnly||(state.chatBusy&&!isRec)||sttBusy);
 }
 const hasText=Boolean(queryInput.value.trim());
 const files=Array.isArray(state.attachedFiles)?state.attachedFiles:[];
 const readyCount=files.filter(f=>f.status==='ready'&&f.attachment_id).length;
 const hasUploading=files.some(f=>f.status==='uploading');
 const hasInput=!isReadOnly&&(hasText||readyCount>0);
 const active=hasInput&&!hasUploading&&!state.chatBusy;
 queryForm.classList.toggle('has-text',hasInput&&!hasUploading);
 queryForm.classList.toggle('has-attachments',files.length>0);
 queryForm.classList.toggle('is-readonly',isReadOnly);
 if(submitBtn){
  submitBtn.disabled=Boolean(isReadOnly||state.chatBusy||hasUploading);
  submitBtn.setAttribute('aria-disabled',String(!active));
  submitBtn.tabIndex=active?0:-1;
 }
}
function formatShortTime(isoStr){
 if(!isoStr)return '';
 const d=new Date(isoStr);
 if(Number.isNaN(d.getTime()))return '';
 return d.toLocaleString('tr-TR',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'});
}
function formatDurationTr(seconds){
 if(seconds==null||Number.isNaN(Number(seconds)))return 'Henüz ölçülmedi';
 const total=Math.max(0,Math.round(Number(seconds)));
 if(total<60)return `${total} sn`;
 const mins=Math.floor(total/60),secs=total%60;
 if(mins<60)return secs>0?`${mins} dk ${secs} sn`:`${mins} dk`;
 const hrs=Math.floor(mins/60),remMins=mins%60;
 return remMins>0?`${hrs} sa ${remMins} dk`:`${hrs} sa`;
}
function formatScanSpeedTr(spd){
 if(spd==null||Number.isNaN(Number(spd)))return '';
 const n=Number(spd);
 if(n<=0)return '';
 if(n>=10)return `${Math.round(n).toLocaleString('tr-TR')} dosya/sn`;
 if(n>=1)return `${n.toLocaleString('tr-TR',{minimumFractionDigits:1,maximumFractionDigits:1})} dosya/sn`;
 const perMin=n*60;
 if(perMin<0.01)return '<0,01 dosya/dk';
 if(perMin>=10)return `${perMin.toLocaleString('tr-TR',{maximumFractionDigits:1})} dosya/dk`;
 if(perMin>=1)return `${perMin.toLocaleString('tr-TR',{minimumFractionDigits:1,maximumFractionDigits:1})} dosya/dk`;
 return `${perMin.toLocaleString('tr-TR',{minimumFractionDigits:2,maximumFractionDigits:2})} dosya/dk`;
}
function renderScanTelemetryBar(host,run,{isPaused=false,isDiscovering=false}={}){
 if(!host)return;
 host.replaceChildren();
 if(!run){host.hidden=true;return;}
 const items=[];
 const isWaiting=!isPaused&&run.queue_state==='waiting';
 const spdLabel=formatScanSpeedTr(run.speed_files_per_sec);
 if(!isPaused&&spdLabel){
  items.push([isDiscovering?'Keşif hızı':'İlerleme hızı',spdLabel]);
 }else if(!isPaused&&!isWaiting&&!isDiscovering&&['running','discovering'].includes(String(run.status||''))){
  items.push(['İlerleme hızı','Ölçülüyor…']);
 }
 if(isPaused){
  items.push(['Tahmini kalan süre','Duraklatıldı']);
 }else if(isWaiting){
  items.push(['Durum','Sırada bekliyor']);
 }else if(run.eta_measured&&run.eta_seconds!=null){
  items.push(['Tahmini kalan süre',formatDurationTr(run.eta_seconds)]);
 }else if(run.eta_note){
  items.push(['Tahmini kalan süre',String(run.eta_note)]);
 }
 if(run.elapsed_seconds!=null){
  items.push(['Geçen süre',formatDurationTr(run.elapsed_seconds)]);
 }
 if(!items.length){host.hidden=true;return;}
 host.hidden=false;
 for(const [lbl,val] of items){
  const chip=document.createElement('div');
  chip.className='telemetry-chip';
  const sp=document.createElement('span');
  sp.textContent=lbl;
  const st=document.createElement('strong');
  st.textContent=val;
  chip.append(sp,st);
  host.append(chip);
 }
}
function formatBytesGb(bytes){
 const num=Number(bytes||0);
 if(!num||num<=0)return '0 GB';
 return `${(num/(1024**3)).toFixed(1)} GB`;
}
function createSvgIcon(paths,viewBox='0 0 24 24',size=17){
 const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
 svg.setAttribute('viewBox',viewBox);
 svg.setAttribute('width',String(size));
 svg.setAttribute('height',String(size));
 svg.setAttribute('fill','none');
 svg.setAttribute('stroke','currentColor');
 svg.setAttribute('stroke-width','2');
 svg.setAttribute('stroke-linecap','round');
 svg.setAttribute('stroke-linejoin','round');
 svg.setAttribute('aria-hidden','true');
 (Array.isArray(paths)?paths:[paths]).forEach(spec=>{
  if(typeof spec==='string'){
   const p=document.createElementNS('http://www.w3.org/2000/svg','path');
   p.setAttribute('d',spec);
   svg.append(p);
  }else if(Array.isArray(spec)&&typeof spec[0]==='string'){
   const el=document.createElementNS('http://www.w3.org/2000/svg',spec[0]);
   if(spec[1]&&typeof spec[1]==='object')Object.entries(spec[1]).forEach(([k,v])=>el.setAttribute(k,String(v)));
   svg.append(el);
  }else if(spec&&typeof spec==='object'){
   const el=document.createElementNS('http://www.w3.org/2000/svg',spec.tag||'path');
   Object.entries(spec).forEach(([k,v])=>{if(k!=='tag')el.setAttribute(k,String(v));});
   svg.append(el);
  }
 });
 return svg;
}
const DEFAULT_CLOUD_REST_MODELS=[
 'gemini-3.5-flash-lite',
 'gemini-3.1-flash-lite',
 'gemini-3.8-flash',
 'gemini-4-hydrogen',
 'gemini-3.6-flash',
 'gemini-3-flash-preview',
 'gemini-2.5-flash-lite',
 'gemma-4-26b-a4b-it',
 'gemma-4-31b-it'
];
const CLOUD_REST_MODEL_HINTS={
 'gemini-3.5-flash-lite':{title:'Gemini 3.5 Flash-Lite',sub:'15/dk · 500/gün · Varsayılan sohbet ve e-posta'},
 'gemini-3.1-flash-lite':{title:'Gemini 3.1 Flash-Lite',sub:'15/dk · 500/gün · Günlük işler alternatifi'},
 'gemini-3.8-flash':{title:'Gemini 3.8 Flash',sub:'5/dk · 20/gün · Zor belge ve çok adımlı analiz'},
 'gemini-4-hydrogen':{title:'Gemini 4 Hydrogen',sub:'5/dk · 20/gün · Karmaşık araştırma soruları'},
 'gemini-3.6-flash':{title:'Gemini 3.6 Flash',sub:'5/dk · 20/gün · Ayrıntılı analiz alternatifi'},
 'gemini-3-flash-preview':{title:'Gemini 3 Flash Preview',sub:'5/dk · 20/gün · Önizleme modeli'},
 'gemini-2.5-flash-lite':{title:'Gemini 2.5 Flash-Lite',sub:'10/dk · 20/gün · Eski seçenek (2.5 erişimi)'},
 'gemma-4-26b-a4b-it':{title:'Gemma 4 26B A4B',sub:'16K giriş tokenı/dk · Kısa metin ve özet'},
 'gemma-4-31b-it':{title:'Gemma 4 31B',sub:'16K giriş tokenı/dk · Kısa metin ve özet'}
};
function parseCloudModelName(rawName){
 const name=String(rawName||'').trim().replace(/^models\//i,'');
 if(/^gemma-/i.test(name)){
  const cleaned=name.replace(/^gemma-/i,'').replace(/-it$/i,'').replace(/-/g,' ').replace(/\b\w/g,c=>c.toUpperCase());
  return {brand:'Gemma',variant:cleaned,family:name,raw:name};
 }
 if(/^gemini-/i.test(name)){
  const cleaned=name.replace(/^gemini-/i,'').replace(/-/g,' ').replace(/\b\w/g,c=>c.toUpperCase()).replace(/\bFlash\b/i,'Flash').replace(/\bLite\b/i,'Lite');
  return {brand:'Gemini',variant:cleaned,family:name,raw:name};
 }
 return {brand:name?'Bulut':'Gemini',variant:name||'Otomatik',family:name||'gemini-3.5-flash-lite',raw:name};
}
function getActiveModelSummary(){
 const select=$('local-model-select');
 const selectedVal=select?.value||state.modelChoice||'@cloud';
 const isCloud=selectedVal==='@cloud'||selectedVal==='@gemini';
 const external=state.apiModels.find(m=>m.choice===(selectedVal==='@cloud'?state.defaultApiModel:selectedVal));
 if(external)return {isCloud:true,backend:'external',parsed:null,brand:'Bulut',variant:external.label,thinkCurrent:'Otomatik',badgeText:external.label};
 const cp=state.cloudInfo||{};
 if(isCloud){
  const activeCloudStr=cp.gemini_model||cp.model||'gemini-3.5-flash-lite';
  const parsed=parseCloudModelName(activeCloudStr);
  return {
   isCloud:true,
   backend:cp.active_backend||'none',
   parsed,
   brand:parsed.brand,
   variant:parsed.variant,
   thinkPill:'',
   thinkCurrent:'Otomatik',
   badgeText:`Bulut · ${parsed.variant}`
  };
 }
 const shared=state.sharedModels.find(model=>model.choice===selectedVal);
 const thinkOn=Boolean(state.chatThinkPreference ?? state.thinkEnabled);
 return {
  isCloud:false,
  backend:'shared',
  parsed:null,
  brand:'Paylaşılan',
  variant:shared?.label||'Model seçin',
  thinkPill:thinkOn?'Düşünme':'',
  thinkCurrent:thinkOn?'Açık · Derin düşünme':'Kapalı · Hızlı',
  badgeText:shared?`Paylaşılan · ${shared.label}`:'Model seçin'
 };
}
function updateStudioModelDisplay(){
 const summary=getActiveModelSummary();
 const brandEl=$('studio-model-brand');
 const variantEl=$('studio-model-variant');
 const sidebarBadge=$('sidebar-model-badge');
 const settingsSub=$('settings-model-sub');
 if(brandEl)brandEl.textContent=summary.brand;
 if(variantEl)variantEl.textContent=summary.variant;
 if(sidebarBadge)sidebarBadge.textContent=summary.badgeText;
 if(settingsSub)settingsSub.textContent=summary.badgeText;
}
async function selectCloudModelAndTier(modelName){
 if(!canAccessArchive()){
  if(state.cloudInfo&&state.cloudInfo.ready){
   state.modelChoice='@cloud';
   try{localStorage.setItem('iz_chat_model','@cloud');}catch{}
   syncLocalModelUI(state.cloudInfo);
   closeModelPicker();
   return;
  }
  closeModelPicker();
  openAuthDialog('Bulut model ayarlarını değiştirmek için giriş yapın.');
  return;
 }
 if(state.cloudPickerSaving)return;
 state.cloudPickerSaving=true;
 const pop=$('model-picker-popover');
 if(pop)pop.classList.add('is-saving');
 try{
  const res=await api('/api/models/cloud',{gemini_model:modelName});
  state.modelChoice=state.defaultApiModel?'@gemini':'@cloud';
  try{localStorage.setItem('iz_chat_model',state.modelChoice);}catch{}
  renderCloudManagerState(res);
  syncLocalModelUI(res);
  closeModelPicker();
  notice(`Model güncellendi: ${res.model||modelName}`);
 }catch(error){
  notice(error.message||'Model değiştirilemedi.',true);
 }finally{
  state.cloudPickerSaving=false;
  if(pop)pop.classList.remove('is-saving');
 }
}
function closeThinkingFlyout(){
 state.activeThinkingTarget=null;
 const pop=$('model-picker-popover');
 const flyout=$('thinking-flyout');
 if(pop)pop.classList.remove('is-submenu-inline');
 if(flyout){flyout.hidden=true;flyout.replaceChildren();}
 document.querySelectorAll('.model-picker-row.is-submenu-open').forEach(r=>r.classList.remove('is-submenu-open'));
 document.querySelectorAll('.model-picker-arrow-btn[aria-expanded="true"]').forEach(b=>b.setAttribute('aria-expanded','false'));
}
function openThinkingFlyout(target, rowEl, arrowBtn){
 const pop=$('model-picker-popover');
 const flyout=$('thinking-flyout');
 if(!pop||!flyout||!target)return;
 state.activeThinkingTarget=target;
 document.querySelectorAll('.model-picker-row.is-submenu-open').forEach(r=>r.classList.remove('is-submenu-open'));
 document.querySelectorAll('.model-picker-arrow-btn[aria-expanded="true"]').forEach(b=>b.setAttribute('aria-expanded','false'));
 if(rowEl)rowEl.classList.add('is-submenu-open');
 if(arrowBtn)arrowBtn.setAttribute('aria-expanded','true');

 flyout.replaceChildren();
 const head=document.createElement('div');head.className='thinking-flyout-head';
 const backBtn=document.createElement('button');backBtn.type='button';backBtn.className='thinking-flyout-back';
 backBtn.append(createSvgIcon('M15 18l-6-6 6-6','0 0 24 24',15));
 const backTxt=document.createElement('span');backTxt.textContent='Geri';
 backBtn.append(backTxt);
 backBtn.addEventListener('click',e=>{e.stopPropagation();closeThinkingFlyout();});
 const titleEl=document.createElement('span');titleEl.className='thinking-flyout-title';
 titleEl.textContent=`Düşünme düzeyi · ${target.shortTitle||target.title}`;
 head.append(backBtn,titleEl);
 flyout.append(head);

 const select=$('local-model-select');
 const selectedVal=select?select.value:(state.modelChoice||'@cloud');
 const isCloudSelected=selectedVal==='@gemini'||(selectedVal==='@cloud'&&!state.defaultApiModel);
 const isThisLocal=!isCloudSelected&&selectedVal===target.name;
 const thinkOn=Boolean(state.chatThinkPreference ?? state.thinkEnabled);
 [
  {val:false,title:'Kapalı · Hızlı yanıt',sub:'Doğrudan ve kısa sürede cevap üretir'},
  {val:true,title:'Açık · Derin düşünme',sub:'Destekleyen modellerde adım adım akıl yürütür'}
 ].forEach(opt=>{
  const active=isThisLocal&&thinkOn===opt.val;
  const btn=document.createElement('button');
  btn.type='button';
  btn.className='thinking-level-opt'+(active?' is-active':'');
  const checkSlot=document.createElement('span');checkSlot.className='tl-check';
  if(active)checkSlot.append(createSvgIcon('M20 6L9 17l-5-5','0 0 24 24',15));
  const textWrap=document.createElement('span');textWrap.className='tl-text';
  const tTitle=document.createElement('strong');tTitle.textContent=opt.title;
  const tSub=document.createElement('small');tSub.textContent=opt.sub;
  textWrap.append(tTitle,tSub);
  btn.append(checkSlot,textWrap);
  btn.addEventListener('click',e=>{
   e.stopPropagation();
   if(select&&select.value!==target.name){
    select.value=target.name;
    select.dispatchEvent(new Event('change',{bubbles:true}));
   }else{
    state.modelChoice=target.name;
    try{localStorage.setItem('iz_chat_model',target.name);}catch{}
   }
   state.chatThinkPreference=opt.val;
   try{localStorage.setItem('iz_chat_think',String(opt.val));}catch{}
   syncChatThinkControl();
   closeModelPicker();
  });
  flyout.append(btn);
 });

 flyout.hidden=false;
 const popRect=pop.getBoundingClientRect();
 const flyRect=flyout.getBoundingClientRect();
 const fitsBeside=window.innerWidth>=660&&(popRect.right+256)<=(window.innerWidth-8);
 if(fitsBeside&&rowEl){
  pop.classList.remove('is-submenu-inline');
  const rowRect=rowEl.getBoundingClientRect();
  const maxTop=Math.max(6,popRect.height-flyRect.height-6);
  const relTop=Math.max(6,Math.min(rowRect.top-popRect.top-4,maxTop));
  flyout.style.top=`${Math.round(relTop)}px`;
  flyout.style.left='calc(100% + 8px)';
 }else{
  pop.classList.add('is-submenu-inline');
  flyout.style.top='';
  flyout.style.left='';
 }
}
function renderModelPickerPopover(){
 const listEl=$('model-picker-list');
 if(!listEl)return;
 closeThinkingFlyout();
 listEl.replaceChildren();
 const select=$('local-model-select');
 const selectedVal=select?select.value:(state.modelChoice||'@cloud');
 const isCloudSelected=selectedVal==='@gemini'||(selectedVal==='@cloud'&&!state.defaultApiModel);
 const cp=state.cloudInfo||{};
 const cloudReady=Boolean(cp.ready);

 const makeOptionRow=({title,sub,active=false,locked=false,submenuTarget=null,onClick})=>{
  const row=document.createElement('div');
  row.className='model-picker-row'+(active?' is-active':'')+(locked?' is-locked':'');
  const btn=document.createElement('button');
  btn.type='button';
  btn.className='model-picker-option'+(active?' is-active':'')+(locked?' is-locked':'');
  const iconSlot=document.createElement('span');iconSlot.className='model-picker-icon-slot';
  if(locked){
   iconSlot.append(createSvgIcon([{tag:'rect',x:5,y:11,width:14,height:10,rx:2},'M7 11V7a5 5 0 0 1 10 0v4'],'0 0 24 24',16));
  }else if(active){
   iconSlot.append(createSvgIcon('M20 6L9 17l-5-5','0 0 24 24',17));
  }
  const txt=document.createElement('span');txt.className='model-picker-text';
  const tEl=document.createElement('strong');tEl.textContent=title;
  txt.append(tEl);
  if(sub){
   const sEl=document.createElement('small');sEl.textContent=sub;
   txt.append(sEl);
  }
  btn.append(iconSlot,txt);
  btn.addEventListener('click',onClick);
  row.append(btn);
  if(submenuTarget&&!locked){
   const arrowBtn=document.createElement('button');
   arrowBtn.type='button';
   arrowBtn.className='model-picker-arrow-btn';
   arrowBtn.setAttribute('aria-haspopup','menu');
   arrowBtn.setAttribute('aria-expanded','false');
   arrowBtn.setAttribute('aria-label',`${submenuTarget.shortTitle||title} düşünme düzeyi`);
   arrowBtn.title='Düşünme düzeyini seç';
   arrowBtn.append(createSvgIcon('M9 6l6 6-6 6','0 0 24 24',15));
   arrowBtn.addEventListener('click',e=>{
    e.stopPropagation();
    if(state.activeThinkingTarget&&state.activeThinkingTarget.key===submenuTarget.key){
     closeThinkingFlyout();
    }else{
     openThinkingFlyout(submenuTarget,row,arrowBtn);
    }
   });
   btn.addEventListener('keydown',e=>{
    if(e.key==='ArrowRight'){
     e.preventDefault();
     openThinkingFlyout(submenuTarget,row,arrowBtn);
    }
   });
   row.append(arrowBtn);
  }
  return row;
 };

 const lbl=document.createElement('div');lbl.className='model-picker-section-label';lbl.textContent='Bulut Modelleri (Gemini API)';
 listEl.append(lbl);
 const restCandidates=[...(Array.isArray(state.cloudRestModels)&&state.cloudRestModels.length?state.cloudRestModels:DEFAULT_CLOUD_REST_MODELS)];
 const currentGemModel=cp.gemini_model||cp.model;
 if(currentGemModel&&!restCandidates.includes(currentGemModel))restCandidates.unshift(currentGemModel);
 restCandidates.forEach(mName=>{
  const parsed=parseCloudModelName(mName);
  const hint=CLOUD_REST_MODEL_HINTS[mName];
  const isCurrent=cloudReady&&isCloudSelected&&currentGemModel===mName;
  const title=hint?hint.title:`${parsed.brand} ${parsed.variant}`;
  const subBase=hint?hint.sub:'Gemini API modeli';
  listEl.append(makeOptionRow({
   title,
   sub:isCurrent?`Etkin · ${subBase}`:(cloudReady?subBase:`${subBase} · API anahtarı gerekli`),
   active:isCurrent,
   locked:!cloudReady,
   onClick:()=>{
    if(!cloudReady){
     closeModelPicker();
     openModelManager();
     return;
    }
    selectCloudModelAndTier(mName);
   }
  }));
 });

 const apiModels=state.apiModels.filter(model=>model.ready);
 if(apiModels.length){
  const heading=document.createElement('div');
  heading.className='model-picker-section-label';
  heading.textContent='Diğer bulut modelleri';
  listEl.append(heading);
  apiModels.forEach(model=>listEl.append(makeOptionRow({
   title:model.label,
   sub:model.choice===state.defaultApiModel?'Varsayılan bulut modeli':model.provider,
   active:selectedVal===model.choice||(selectedVal==='@cloud'&&state.defaultApiModel===model.choice),
   onClick:()=>{
    select.value=model.choice;
    select.dispatchEvent(new Event('change',{bubbles:true}));
    closeModelPicker();
   }
  })));
 }
 if(state.sharedModels.length){
  const heading=document.createElement('div');
  heading.className='model-picker-section-label';
  heading.textContent='Paylaşılan Modeller';
  listEl.append(heading);
  state.sharedModels.forEach(model=>{
   listEl.append(makeOptionRow({
    title:model.label,
    sub:model.model+(model.online?' · Bağlı':' · Çevrimdışı'),
    active:selectedVal===model.choice,
    locked:!model.online,
    onClick:()=>{
     if(!model.online){notice('Bilgisayardaki model bağlayıcısını başlatın.',true);return;}
     select.value=model.choice;
     select.dispatchEvent(new Event('change',{bubbles:true}));
     closeModelPicker();
    }
   }));
  });
 }
}
function openModelPicker(){
 closeAttachPopover();
 const pop=$('model-picker-popover'),trigger=$('studio-model-trigger');
 if(!pop||!trigger)return;
 renderModelPickerPopover();
 pop.hidden=false;
 trigger.setAttribute('aria-expanded','true');
 if(canAccessArchive())refreshSharedModels().catch(()=>{});
}
function closeModelPicker(){
 closeThinkingFlyout();
 const pop=$('model-picker-popover'),trigger=$('studio-model-trigger');
 if(pop)pop.hidden=true;
 if(trigger)trigger.setAttribute('aria-expanded','false');
}
function toggleModelPicker(){
 const pop=$('model-picker-popover');
 if(!pop)return;
 if(pop.hidden)openModelPicker();
 else closeModelPicker();
}
function syncChatThinkControl(){
 const toggle=$('chat-think-toggle');
 const select=$('local-model-select');
 const local=Boolean(select?.value.startsWith('shared:'));
 if(toggle){
  toggle.checked=state.chatThinkPreference ?? state.thinkEnabled;
  toggle.disabled=!local;
  const lbl=toggle.closest('label');
  if(lbl)lbl.hidden=!local;
 }
 updateStudioModelDisplay();
 const pop=$('model-picker-popover');
 if(pop&&!pop.hidden)renderModelPickerPopover();
}
function syncLocalModelUI(info={}){
 if(typeof info.think_enabled==='boolean')state.thinkEnabled=info.think_enabled;
 if(Array.isArray(info.shared_models))state.sharedModels=info.shared_models;
 if(Array.isArray(info.api_models))state.apiModels=info.api_models;
 if(typeof info.default_api_model==='string')state.defaultApiModel=info.default_api_model;
 const cp=info.cloud_provider||((info&&typeof info==='object'&&('ready' in info||'active_backend' in info))?info:null);
 if(cp)state.cloudInfo=cp;
 const select=$('local-model-select');
 if(select){
  const defaultModel=state.apiModels.find(m=>m.choice===state.defaultApiModel);
  select.replaceChildren(new Option(defaultModel?.label||String(state.cloudInfo?.model||'Bulut Gemini'),'@cloud'));
  if(defaultModel)select.append(new Option('Gemini','@gemini'));
  state.apiModels.filter(m=>m.ready).forEach(m=>select.append(new Option(m.label,m.choice)));
  state.sharedModels.forEach(model=>select.append(new Option(model.label,model.choice)));
  select.value=Array.from(select.options).some(option=>option.value===state.modelChoice)?state.modelChoice:'@cloud';
 }
 syncChatThinkControl();
 const thinkStatus=$('overview-think-status');
 if(thinkStatus)thinkStatus.textContent='Göreve göre';
 if(typeof syncMailModelSelectors==='function')syncMailModelSelectors();
}
function syncJobsModelUI(info={}, isJobsEndpoint=false){
 if(!isJobsEndpoint)return;
 state.deepModel=info.deep_model??info.active_model??'';
 if(typeof info.deep_think_enabled==='boolean')state.deepThinkEnabled=info.deep_think_enabled;
 else if(typeof info.think_enabled==='boolean')state.deepThinkEnabled=info.think_enabled;
 const models=info.deep_models??info.models;
 if(Array.isArray(models))state.deepModels=models;
 const select=$('jobs-model-select');
 const available=state.deepModels||[];
 const online=available.some(model=>model.online);
 if(select){
  select.replaceChildren(new Option(online?'Paylaşılan model seçin':'Bağlı paylaşılan model yok',''));
  available.forEach(model=>{
   const option=new Option(model.label+(model.online?'':' · Çevrimdışı'),model.choice);
   option.disabled=!model.online;
   select.append(option);
  });
  select.value=available.some(model=>model.choice===state.deepModel)?state.deepModel:'';
 }
 const locked=Boolean(info.is_running||info.stop_requested);
 const ready=available.some(model=>model.online&&model.choice===state.deepModel);
 if(select)select.disabled=locked||!online;
 const start=document.querySelector('[data-job="start"]');
 if(start)start.disabled=locked||!ready;
 const thinkToggle=$('jobs-think-toggle');
 if(thinkToggle){thinkToggle.checked=Boolean(state.deepThinkEnabled);thinkToggle.disabled=locked||!ready;}
 const thinkLabel=$('jobs-think-label');
 if(thinkLabel)thinkLabel.textContent=state.deepThinkEnabled?'Açık':'Kapalı';
 $('jobs-model-group')?.classList.toggle('is-disabled',locked);
 $('jobs-think-group')?.classList.toggle('is-disabled',locked);
}
function externalCloudFeedback(message){$('external-cloud-feedback').textContent=message;}
function renderExternalCloudSettings(data){
 state.externalCloudSettings=data;
 const provider=$('external-cloud-provider');
 const prior=provider.value;
 provider.replaceChildren(...Object.entries(data.providers).map(([id,p])=>new Option(p.label+(p.ready?' · Anahtar var':''),id)));
 if(data.providers[prior])provider.value=prior;
 const defaults=$('external-cloud-default');
 defaults.replaceChildren(new Option('Gemini API',''),...data.models.map(m=>new Option(m.label,m.choice)));
 defaults.value=data.default_model;
 $('external-qwen-workspace').value=data.qwen_workspace;
 syncLocalModelUI({api_models:data.models,default_api_model:data.default_model});
 syncExternalCloudProvider();
}
function syncExternalCloudProvider(){
 const data=state.externalCloudSettings;
 if(!data)return;
 const provider=$('external-cloud-provider').value;
 const key=$('external-cloud-key');
 key.value='';
 key.placeholder=data.providers[provider]?.ready?'Mevcut anahtar kayıtlı':'Anahtarı girin';
 $('external-qwen-settings').hidden=provider!=='qwen';
 $('external-cloud-test-model').replaceChildren(...data.models.filter(m=>m.provider===provider).map(m=>new Option(m.label,m.choice)));
}
async function refreshExternalCloudSettings(){
 const host=$('external-cloud-settings');
 const admin=!state.auth?.auth_enforced||isAdminUser();
 host.hidden=!admin;
 if(admin)renderExternalCloudSettings(await api('/api/models/cloud/providers'));
}
async function saveExternalCloudSettings(event){
 event.preventDefault();
 const body={provider:$('external-cloud-provider').value,default_model:$('external-cloud-default').value};
 const key=$('external-cloud-key').value.trim();
 if(key)body.api_key=key;
 if(body.provider==='qwen')body.qwen_workspace=$('external-qwen-workspace').value.trim();
 try{
  renderExternalCloudSettings(await api('/api/models/cloud/providers',body,'PUT'));
  externalCloudFeedback('Bulut ayarları kaydedildi.');
 }catch(error){externalCloudFeedback(error.message);}
}
async function testExternalCloud(){
 const button=$('external-cloud-test');
 button.disabled=true;
 externalCloudFeedback('Bağlantı test ediliyor…');
 try{
  const result=await api('/api/models/cloud/providers/test',{model:$('external-cloud-test-model').value});
  externalCloudFeedback(result.message);
 }catch(error){externalCloudFeedback(error.message);}
 finally{button.disabled=false;}
}
async function clearExternalCloudKey(){
 try{
  renderExternalCloudSettings(await api('/api/models/cloud/providers',{provider:$('external-cloud-provider').value,clear_key:true},'PUT'));
  externalCloudFeedback('Kaydedilen API anahtarı kaldırıldı.');
 }catch(error){externalCloudFeedback(error.message);}
}
function setCloudFeedback(message, isError=false){
 const el=$('cloud-mgr-feedback');
 if(!el)return;
 if(!message){el.hidden=true;el.textContent='';el.classList.remove('is-error');return;}
 el.hidden=false;
 el.textContent=message;
 el.classList.toggle('is-error',Boolean(isError));
}
function renderCloudManagerState(data={}){
 const cp=(data&&data.cloud_provider)?data.cloud_provider:data;
 if(cp&&typeof cp==='object'&&('ready' in cp||'active_backend' in cp)){
  state.cloudInfo=cp;
 }
 const info=state.cloudInfo||{};
 const badge=$('cloud-mgr-status-badge');
 const summary=$('cloud-mgr-summary');
 const errEl=$('cloud-mgr-error');
 const gemModelIn=$('cloud-gemini-model-input');
 const apiKeyIn=$('cloud-api-key-input');
 const clearKeyBtn=$('cloud-clear-key-btn');

 if(badge){
  if(info.ready){
   badge.textContent='Hazır · API';
   badge.className='tag ok';
  }else{
   badge.textContent='API Anahtarı Gerekli';
   badge.className='tag warn';
  }
 }
 if(summary){
  const activeModel=info.gemini_model||info.model||'gemini-3.5-flash-lite';
  summary.textContent=info.rest_api_configured
   ?`Gemini API Anahtarı: Kayıtlı (${info.rest_api_key_masked||'****'}) · Etkin model: ${activeModel}`
   :'Gemini API Anahtarı: Yok — bulut yanıtlar için anahtar girin';
 }
 const errText=info.last_cloud_error||'';
 if(errEl){
  if(errText){errEl.hidden=false;errEl.textContent=errText;}
  else{errEl.hidden=true;errEl.textContent='';}
 }
 if(gemModelIn&&info.gemini_model&&document.activeElement!==gemModelIn){
  gemModelIn.value=info.gemini_model;
 }
 if(Array.isArray(data.rest_models)){
  state.cloudRestModels=data.rest_models.map(m=>String(m));
  const dl=$('cloud-gemini-models-list');
  if(dl){
   const catalogMap=new Map((Array.isArray(data.rest_model_catalog)?data.rest_model_catalog:[]).map(item=>[String(item.id||''),item]));
   dl.replaceChildren(...data.rest_models.map(m=>{
    const mid=String(m);
    const o=document.createElement('option');
    o.value=mid;
    const cat=catalogMap.get(mid);
    const hint=CLOUD_REST_MODEL_HINTS[mid];
    if(cat){
     const quota=cat.rpm&&cat.rpd?`${cat.rpm} dk / ${cat.rpd} gün`:(cat.tpm?`${Math.round(cat.tpm/1000)}K TPM`:'');
     o.textContent=[quota,cat.role].filter(Boolean).join(' · ');
    }else if(hint){
     o.textContent=hint.sub;
    }
    return o;
   }));
  }
 }
 if(apiKeyIn){
  apiKeyIn.placeholder=info.rest_api_configured
   ?`Kayıtlı (${info.rest_api_key_masked||'****'}) — değiştirmek için yeni anahtar girin`
   :'AIza... (Gemini API anahtarı)';
 }
 if(clearKeyBtn){
  clearKeyBtn.hidden=!(info.rest_api_configured&&info.rest_api_key_source==='config');
 }
}
async function refreshCloudModelsSettings(){
 const data=await api('/api/models/cloud');
 renderCloudManagerState(data);
 syncLocalModelUI(data);
 return data;
}
async function handleCloudSettingsSubmit(event){
 event.preventDefault();
 const saveBtn=$('cloud-save-btn');
 const gemModelIn=$('cloud-gemini-model-input');
 const apiKeyIn=$('cloud-api-key-input');
 if(saveBtn)saveBtn.disabled=true;
 setCloudFeedback('Bulut ayarları kaydediliyor…');
 try{
  const body={
   gemini_model:(gemModelIn?.value||'').trim()||'gemini-3.5-flash-lite'
  };
  const rawKey=(apiKeyIn?.value||'').trim();
  if(rawKey)body.gemini_api_key=rawKey;
  const res=await api('/api/models/cloud',body);
  if(apiKeyIn)apiKeyIn.value='';
  renderCloudManagerState(res);
  syncLocalModelUI(res);
  setCloudFeedback(res.message||'Bulut Gemini ayarları kaydedildi.');
  notice(res.message||'Bulut Gemini ayarları kaydedildi.');
  refresh().catch(()=>{});
 }catch(error){
  setCloudFeedback(error.message||'Bulut ayarları kaydedilemedi.',true);
  notice(error.message,true);
 }finally{
  if(saveBtn)saveBtn.disabled=false;
 }
}
async function handleCloudClearKey(){
 const btn=$('cloud-clear-key-btn');
 if(!window.confirm('Kayıtlı Gemini API anahtarını kaldırmak istiyor musunuz?'))return;
 if(btn)btn.disabled=true;
 try{
  const res=await api('/api/models/cloud',{clear_api_key:true});
  renderCloudManagerState(res);
  syncLocalModelUI(res);
  setCloudFeedback('Kayıtlı Gemini API anahtarı kaldırıldı.');
  notice('Kayıtlı Gemini API anahtarı kaldırıldı.');
  refresh().catch(()=>{});
 }catch(error){
  setCloudFeedback(error.message||'Anahtar kaldırılamadı.',true);
  notice(error.message,true);
 }finally{
  if(btn)btn.disabled=false;
 }
}
async function handleCloudTestConnection(){
 const btn=$('cloud-test-btn');
 const gemModelIn=$('cloud-gemini-model-input');
 const apiKeyIn=$('cloud-api-key-input');
 if(btn)btn.disabled=true;
 setCloudFeedback('Bulut Gemini bağlantısı test ediliyor…');
 try{
  const body={};
  const gemModel=(gemModelIn?.value||'').trim();
  if(gemModel)body.gemini_model=gemModel;
  const rawKey=(apiKeyIn?.value||'').trim();
  if(rawKey)body.gemini_api_key=rawKey;
  const res=await api('/api/models/cloud/test',body);
  renderCloudManagerState(res);
  syncLocalModelUI(res);
  setCloudFeedback(res.message||(res.ok?'Bağlantı başarılı.':'Bağlantı başarısız.'),!res.ok);
  notice(res.message||(res.ok?'Bulut bağlantısı doğrulandı.':'Bulut bağlantısı başarısız.'),!res.ok);
 }catch(error){
  setCloudFeedback(error.message||'Bağlantı testi başarısız oldu.',true);
  notice(error.message,true);
 }finally{
  if(btn)btn.disabled=false;
 }
}
function setMailModelSettingsFeedback(message, isError=false){
 const el=$('mail-model-settings-feedback');
 if(!el)return;
 if(!message){el.hidden=true;el.textContent='';el.classList.remove('is-error');return;}
 el.hidden=false;
 el.textContent=message;
 el.classList.toggle('is-error',Boolean(isError));
}
async function loadMailDraftModelPreference(){
 if(!canAccessArchive())return '';
 const res=await api('/api/mail/model');
 mailState.defaultDraftModel=String(res?.default_draft_model||'');
 if(typeof syncMailModelSelectors==='function')syncMailModelSelectors();
 return mailState.defaultDraftModel;
}
async function openModelManager(options={}){
 if(!canAccessArchive()){
  openAuthDialog('Model yönetimi ve bulut ayarları için giriş yapın.');
  return;
 }
 const dlg=$('model-manager-dialog');
 if(!dlg)return;
 const sharing=options?.focusSection==='shared-models'&&canManageSharedModels();
 $('model-manager-nav').hidden=!canManageSharedModels();
 $('model-settings-content').hidden=sharing;
 $('shared-models-card').hidden=!sharing;
 $('model-manager-settings-view').setAttribute('aria-pressed',String(!sharing));
 $('model-manager-sharing-view').setAttribute('aria-pressed',String(sharing));
 if(!dlg.open){
  dlg.showModal();
 }
 dlg.querySelector('.management-content').scrollTop=0;
 clearTimeout(localShareTimer);
 const visit=++localShareVisit;
 if(sharing){
  const local=isWorkstationView();
  $('local-sharing-panel').hidden=!local;
  $('server-sharing-panel').hidden=local;
  if(local)refreshLocalSharing(true,visit);
  else refreshSharedModels().catch(showSharedModelError);
  return;
 }
 setCloudFeedback('');
 setMailModelSettingsFeedback('');
 if(typeof setVoiceModelsFeedback==='function')setVoiceModelsFeedback('');
 renderCloudManagerState(state.cloudInfo||{});
 if(typeof syncMailModelSelectors==='function')syncMailModelSelectors();
 if(typeof renderVoiceModelsUI==='function')renderVoiceModelsUI();
 const mailCard=$('mail-model-settings-card');
 if(mailCard)mailCard.classList.toggle('is-highlighted',options?.focusSection==='mail-draft-model');
 const voiceCard=$('voice-model-settings-card');
 if(voiceCard)voiceCard.classList.toggle('is-highlighted',options?.focusSection==='voice-models');
 try{
  await Promise.all([
   refreshWorkspaceModels(),
   refreshExternalCloudSettings().catch(error=>externalCloudFeedback(error.message)),
   refreshCloudModelsSettings(),
   loadMailDraftModelPreference().catch(()=>null),
   typeof refreshVoiceModelsStatus==='function'?refreshVoiceModelsStatus().catch(()=>null):Promise.resolve(null)
  ]);
  if(!dlg.open||visit!==localShareVisit)return;
  const reduced=window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if(options?.focusSection==='mail-draft-model'){
   mailCard?.scrollIntoView({behavior:reduced?'instant':'smooth',block:'center'});
   $('mail-draft-model-select')?.focus({preventScroll:true});
  }else if(options?.focusSection==='voice-models'){
   voiceCard?.scrollIntoView({behavior:reduced?'instant':'smooth',block:'center'});
   $('voice-tts-download-btn')?.focus({preventScroll:true});
  }
 }catch(err){notice(err.message,true);}
}
function canManageSharedModels(){
 return state.auth?.auth_enforced?isAdminUser():isWorkstationView();
}
function isWorkstationView(){
 return ['localhost','127.0.0.1','[::1]'].includes(location.hostname);
}
function openSharedModelLink(){
 const url=new URL(location.href);
 if(!url.searchParams.has('model-sharing'))return;
 if(state.auth?.auth_enforced&&!state.auth.authenticated){
  openAuthDialog('Modeli bağlamak için yönetici hesabınızla giriş yapın.');
  return;
 }
 url.searchParams.delete('model-sharing');
 history.replaceState(history.state,'',url);
 if(canManageSharedModels())openModelManager({focusSection:'shared-models'});
 else notice('Model paylaşımı için yönetici yetkisi gerekiyor.',true);
}
function showSharedModelError(error){
 $('shared-model-feedback').textContent=error.message;
}
const localSharePath='/api/models/local/share';
let localShareVisit=0,localShareTimer=0,localShareChange=null,localShareRevision=0;
const localShareMessages={
 starting:'Sunucudan eşleştirme kodu alınıyor…',
 waiting:'Kodu sunucuya girin. Kod 5 dakika geçerlidir.',
 connected:'Model bağlı. Paylaşım arka planda sürüyor.',
 reconnecting:'Sunucu bağlantısı yeniden kuruluyor…',
 stopping:'Paylaşım durduruluyor…'
};
function renderLocalSharing(data){
 const select=$('local-share-model');
 if(Array.isArray(data.models)){
  const preferred=data.model||select.value;
  select.replaceChildren(...data.models.map(model=>new Option(model,model)));
  if(!data.models.length)select.add(new Option('Ollama modeli bulunamadı',''));
  if(data.models.includes(preferred))select.value=preferred;
  $('local-share-feedback').dataset.modelError=data.model_error||'';
 }
 if(data.model&&Array.from(select.options).some(option=>option.value===data.model))select.value=data.model;
 const active=Boolean(localShareMessages[data.state]);
 select.disabled=active||!select.value;
 $('local-share-start').disabled=select.disabled;
 $('local-share-start').hidden=active;
 $('local-share-stop').hidden=!active;
 $('local-share-stop').disabled=data.state==='stopping';
 $('local-share-feedback').textContent=data.message||localShareMessages[data.state]||$('local-share-feedback').dataset.modelError||'';
 $('local-share-code-row').hidden=data.state!=='waiting';
 $('local-share-code').value=data.code||'';
 if(data.state==='waiting'){
  const url=new URL(data.server);
  url.searchParams.set('model-sharing','');
  $('local-share-server').href=url.href;
 }
}
async function refreshLocalSharing(includeModels=false,visit=localShareVisit){
 if(visit!==localShareVisit||!$('model-manager-dialog').open||$('shared-models-card').hidden)return;
 clearTimeout(localShareTimer);
 if(localShareChange)return;
 try{
  const revision=localShareRevision;
  const data=await api(localSharePath+(includeModels?'?include_models=true':''));
  if(visit!==localShareVisit||!$('model-manager-dialog').open||localShareRevision!==revision)return;
  renderLocalSharing(data);
  if(localShareMessages[data.state])localShareTimer=setTimeout(()=>refreshLocalSharing(false,visit),1000);
 }catch(error){
  if(visit!==localShareVisit||!$('model-manager-dialog').open)return;
  $('local-share-feedback').textContent=error.message;
  if(!error.status||error.status>=500)localShareTimer=setTimeout(()=>refreshLocalSharing(includeModels,visit),3000);
 }
}
async function changeLocalSharing(model){
 if(localShareChange)return;
 const button=$(model?'local-share-start':'local-share-stop');
 button.disabled=true;
 const task=api(localSharePath,model?{model}:undefined,model?'POST':'DELETE');
 localShareChange=task;
 localShareRevision++;
 clearTimeout(localShareTimer);
 try{
  const data=await task;
  renderLocalSharing(data);
 }catch(error){
  $('local-share-feedback').textContent=error.message;
  button.disabled=false;
  return;
 }finally{localShareChange=null;}
 refreshLocalSharing();
}
async function copyLocalShareCode(){
 const code=$('local-share-code');
 try{await navigator.clipboard.writeText(code.value);}
 catch{code.focus();code.select();}
}
async function refreshSharedModels(){
 const models=await api('/api/models/shared');
 if(!canAccessArchive())return;
 syncLocalModelUI({shared_models:models});
 const host=$('shared-model-list');
 if(!host||!canManageSharedModels())return;
 host.replaceChildren();
 if(!models.length){
  const empty=document.createElement('p');
  empty.className='muted small';
  empty.textContent='Henüz bağlı model yok.';
  host.append(empty);
 }
 models.forEach(model=>{
  const row=document.createElement('div');
  row.className='shared-model-row';
  const description=document.createElement('div');
  const name=document.createElement('strong');
  name.textContent=model.label;
  const detail=document.createElement('p');
  detail.className='muted small';
  detail.textContent=model.model+(model.online?' · Bağlı':' · Çevrimdışı');
  description.append(name,detail);
  const revoke=document.createElement('button');
  revoke.type='button';
  revoke.className='button secondary danger-ghost small-cta';
  revoke.textContent='Bağlantıyı kaldır';
  revoke.addEventListener('click',async()=>{
   if(!window.confirm(model.label+' paylaşımı kaldırılsın mı?'))return;
   try{
    await api('/api/models/shared/'+encodeURIComponent(model.id),undefined,'DELETE');
    await refreshSharedModels();
   }catch(error){showSharedModelError(error);}
  });
  row.append(description,revoke);
  host.append(row);
 });
}
async function connectSharedModel(event){
 event.preventDefault();
 const form=event.currentTarget;
 const button=form.querySelector('button[type=submit]');
 button.disabled=true;
 const feedback=$('shared-model-feedback');
 feedback.textContent='';
 try{
  const code=String(new FormData(form).get('code')||'').trim().toUpperCase();
  if(!/^[A-F0-9]{4}-?[A-F0-9]{4}-?[A-F0-9]{4}$/.test(code))throw new Error('Bilgisayarda görünen 12 karakterli kodu yazın.');
  const pair=await api('/api/models/shared/claim',{code});
  feedback.textContent=pair.label+' eşleştirildi. Modelin bağlı durumu birkaç saniye içinde görünecek.';
  form.reset();
  await refreshSharedModels();
  setTimeout(()=>{if($('model-manager-dialog').open)refreshSharedModels().catch(()=>{});},2500);
 }catch(error){showSharedModelError(error);}
 finally{button.disabled=false;}
}
function closeModelManager(){
 const dlg=$('model-manager-dialog');
 if(dlg&&dlg.open)dlg.close();
}
async function refreshJobsModelPreview(targetModel,signal){
 const box=$('jobs-model-preview');
 if(!box)return null;
 try{
  const qs=targetModel?`?model=${encodeURIComponent(targetModel)}`:'';
  const prev=await api('/api/jobs/model/preview'+qs,undefined,undefined,{signal});
  if(prev&&prev.needs_migration){
   box.hidden=false;
   box.textContent=`Geçiş önizlemesi (yazmasız): ${prev.target_model||'yerel'} için ${number(prev.affected_sections_count)} bölüm ve ${number(prev.affected_documents_count)} belge yeniden işlenecek · ${number(prev.preserved_valid_documents_during_transition)} geçerli belge yeni sürüm hazır olana kadar korunur.`;
  }else if(prev&&prev.target_model){
   box.hidden=false;
   box.textContent=`Etkin sürüm (${prev.target_model}) ile uyumlu · Eksik bölüm: ${number(prev.affected_sections_count)} · Eksik belge: ${number(prev.affected_documents_count)}`;
  }else{
   box.hidden=true;
  }
  return prev;
 }catch(error){
  if(signal)throw error;
  box.hidden=true;
  return null;
 }
}
async function applyJobsModelSettings({model, thinkEnabled}){
 const body={};
 if(model!==undefined)body.model=model;
 if(thinkEnabled!==undefined)body.think_enabled=Boolean(thinkEnabled);
 try{
  const res=await api('/api/jobs/model',body);
  syncJobsModelUI(res,true);
  const workerStatus=$('worker-status');
  if(workerStatus)workerStatus.textContent=`${res.is_running?'Çalışıyor':'Beklemede'} · ${res.models.find(m=>m.choice===res.active_model)?.label||'Model seçilmedi'}`;
  await refreshJobsModelPreview(res.active_model).catch(()=>{});
  notice('Derin analiz ayarları güncellendi.');
 }catch(error){
  await refreshJobs().catch(()=>{});
  notice(error.message,true);
 }
}
async function api(path, body, method, {signal}={}){
 const resolvedMethod=method||(body===undefined?'GET':'POST');
 const init={method:resolvedMethod,signal};
 if(body!==undefined){init.headers={'Content-Type':'application/json'};init.body=JSON.stringify(body);}
 const response=await fetch(path,init);
 let data;try{data=await response.json();}catch{
  const err=new Error('Sunucudan geçerli bir yanıt alınamadı.');
  err.status=response.status;
  throw err;
 }
 if(!response.ok||data.error){
  const detail=data.detail||data.error||'İşlem başarısız.';
  const err=new Error(typeof detail==='string'?detail:detail.map(x=>x.msg).join('; '));
  err.status=response.status;
  err.code=data.error_code||data.error||null;
  err.retryable=Boolean(data.retryable);
  const ra=response.headers.get('Retry-After')||(data.retry_after!=null?String(data.retry_after):null);
  err.retryAfter=ra?Number(ra):null;
  throw err;
 }
 return data;
}
const ARCHIVE_GATED_VIEWS=new Set(['overview','archive','archive-ops','jobs','analytics','mail','vault','hardware','security','quality']);
function isAuthenticatedUser(){
 return Boolean(!state.auth?.auth_enforced||state.auth?.authenticated);
}
function canAccessArchive(){
 return Boolean(!state.auth?.auth_enforced||state.auth?.permissions?.can_access_archive);
}
function isAdminUser(){
 return Boolean(state.auth?.permissions?.is_admin||state.auth?.user?.role==='admin');
}
function computeUserInitials(name,email){
 const cleanName=String(name||'').trim();
 if(cleanName){
  const parts=cleanName.split(/\s+/).filter(Boolean);
  if(parts.length>=2){
   return (parts[0][0]+parts[parts.length-1][0]).toLocaleUpperCase('tr-TR');
  }
  return cleanName.slice(0,2).toLocaleUpperCase('tr-TR');
 }
 const cleanEmail=String(email||'').trim();
 if(cleanEmail)return cleanEmail.slice(0,2).toLocaleUpperCase('tr-TR');
 return 'İZ';
}
function setInlineFeedback(el,message,kind=''){
 if(!el)return;
 el.classList.remove('is-error','is-ok');
 if(!message){
  el.textContent='';
  el.hidden=true;
  return;
 }
 el.textContent=userFacingIssue(message);
 if(kind==='error')el.classList.add('is-error');
 else if(kind==='ok')el.classList.add('is-ok');
 el.hidden=false;
}
function openAuthDialog(reason=''){
 closeModelPicker();
 closeAttachPopover();
 closeAllChatSessionMenus();
 const sheet=$('settings-sheet');
 if(sheet&&sheet.open)sheet.close();
 const wm=$('workspace-menu');
 if(wm&&wm.open)wm.close();
 const dlg=$('auth-dialog');
 if(!dlg)return;
 const reasonEl=$('auth-reason-banner');
 const errEl=$('auth-error');
 if(errEl){errEl.textContent='';errEl.hidden=true;}
 if(reasonEl){
  if(reason){reasonEl.textContent=reason;reasonEl.hidden=false;}
  else{reasonEl.textContent='';reasonEl.hidden=true;}
 }
 if(!dlg.open)dlg.showModal();
 const emailEl=$('auth-email');
 if(emailEl){requestAnimationFrame(()=>{try{emailEl.focus();}catch{}});}
}
function closeAuthDialog(){
 const dlg=$('auth-dialog');
 if(dlg&&dlg.open)dlg.close();
}
function openProfileDialog(){
 if(!isAuthenticatedUser()){
  openAuthDialog();
  return;
 }
 closeModelPicker();
 closeAttachPopover();
 closeAllChatSessionMenus();
 const sheet=$('settings-sheet');
 if(sheet&&sheet.open)sheet.close();
 const wm=$('workspace-menu');
 if(wm&&wm.open)wm.close();
 const dlg=$('profile-dialog');
 if(!dlg)return;
 const user=state.auth?.user||{};
 const isAdmin=isAdminUser();
 const avatar=$('profile-avatar-circle'),nameEl=$('profile-user-name'),emailEl=$('profile-user-email'),roleBadge=$('profile-role-badge');
 const adminShortcut=$('profile-admin-shortcut');
 if(avatar)avatar.textContent=computeUserInitials(user.full_name,user.email);
 if(nameEl)nameEl.textContent=user.full_name||user.email||'Kullanıcı';
 if(emailEl)emailEl.textContent=user.email||'';
 if(roleBadge){
  roleBadge.textContent=isAdmin?'Yönetici':'Kullanıcı';
  roleBadge.className='role-badge '+(isAdmin?'is-admin':'is-user');
 }
 if(adminShortcut)adminShortcut.hidden=!isAdmin;
 const curPw=$('profile-current-password'),newPw=$('profile-new-password'),confPw=$('profile-confirm-password');
 if(curPw)curPw.value='';
 if(newPw)newPw.value='';
 if(confPw)confPw.value='';
 setInlineFeedback($('profile-pw-feedback'),'');
 if(!dlg.open){
  $('profile-password-details').open=false;
  dlg.showModal();
 }
}
function closeProfileDialog(){
 const dlg=$('profile-dialog');
 if(dlg&&dlg.open)dlg.close();
}
function applyPermissionUI(){
 const user=state.auth?.user||null;
 const isAuth=Boolean(state.auth?.authenticated&&user);
 const archiveOk=canAccessArchive();
 const adminOk=isAdminUser();
 const initials=isAuth?computeUserInitials(user.full_name,user.email):'İZ';
 const roleLabel=adminOk?'Yönetici':'Kullanıcı';

 const sCircle=$('sidebar-avatar-circle'),sAvatar=$('sidebar-avatar-text'),sIcon=$('sidebar-avatar-icon'),sName=$('sidebar-user-name'),sSub=$('sidebar-user-sub');
 if(sCircle)sCircle.classList.toggle('is-anon',!isAuth);
 if(sAvatar){sAvatar.textContent=initials;sAvatar.hidden=!isAuth;}
 if(sIcon)sIcon.toggleAttribute('hidden',isAuth);
 if(sName)sName.textContent=isAuth?(user.full_name||user.email):'Giriş Yap';
 if(sSub)sSub.textContent=isAuth?roleLabel:'Anonim';

 const topBtn=$('topbar-settings-btn'),topAvatar=$('topbar-avatar-text'),topIcon=$('topbar-avatar-icon');
 if(topBtn){
  topBtn.classList.toggle('is-anon',!isAuth);
  const tip=isAuth?`${user.full_name||user.email} (${roleLabel})`:'Giriş yapın';
  topBtn.title=tip;
  topBtn.setAttribute('aria-label',isAuth?`Hesabım: ${user.full_name||user.email}`:'Giriş yapın');
 }
 if(topAvatar){topAvatar.textContent=initials;topAvatar.hidden=!isAuth;}
 if(topIcon)topIcon.toggleAttribute('hidden',isAuth);

 const accTitle=$('settings-account-title'),accSub=$('settings-account-sub'),accAdminBtn=$('settings-admin-btn'),accAdminOauthBtn=$('settings-admin-oauth-btn');
 if(accTitle)accTitle.textContent=isAuth?'Hesabım ve Şifre':'Oturum Aç';
 if(accSub)accSub.textContent=isAuth?`${user.full_name||user.email} (${roleLabel})`:'Anonim · Yalnız Sohbet';
 if(accAdminBtn)accAdminBtn.hidden=!adminOk;
 if(accAdminOauthBtn)accAdminOauthBtn.hidden=!adminOk;

 document.querySelectorAll('[data-view], [data-go]').forEach(el=>{
  const target=el.dataset.view||el.dataset.go;
  const locked=Boolean(target&&ARCHIVE_GATED_VIEWS.has(target)&&!archiveOk);
  el.classList.toggle('is-locked',locked);
  if(locked)el.title='Bu bölüm için giriş yapın';
  else if(el.title==='Bu bölüm için giriş yapın')el.removeAttribute('title');
 });
 const mmBtn=$('open-model-manager-btn');
 if($('settings-shared-models-btn'))$('settings-shared-models-btn').hidden=!canManageSharedModels();
 if(mmBtn){
  mmBtn.classList.toggle('is-locked',!archiveOk);
  if(!archiveOk)mmBtn.title='Model yönetimi için giriş yapın';
  else mmBtn.removeAttribute('title');
 }
 const mmMailBtn=$('settings-mail-model-btn');
 if(mmMailBtn){
  mmMailBtn.classList.toggle('is-locked',!archiveOk);
  if(!archiveOk)mmMailBtn.title='E-posta yanıt modeli seçimi için giriş yapın';
  else mmMailBtn.removeAttribute('title');
 }
 const mmVoiceBtn=$('settings-voice-models-btn');
 if(mmVoiceBtn){
  mmVoiceBtn.classList.toggle('is-locked',!archiveOk);
  if(!archiveOk)mmVoiceBtn.title='Ses ve dikte modeli kurulumu için giriş yapın';
  else mmVoiceBtn.removeAttribute('title');
 }
 if(!archiveOk&&$('settings-mail-model-sub')){
  $('settings-mail-model-sub').textContent='Giriş gerektirir';
 }else if(typeof syncMailModelSelectors==='function'&&typeof mailState!=='undefined'){
  syncMailModelSelectors();
 }
 if(typeof renderVoiceModelsUI==='function')renderVoiceModelsUI();
 document.querySelectorAll('.model-picker-manage-btn').forEach(btn=>{
  btn.classList.toggle('is-locked',!archiveOk);
 });
 const connEl=$('connection');
 if(connEl&&!archiveOk){
  connEl.textContent='Anonim Mod';
  connEl.dataset.state='connected';
 }
 if(typeof renderGoogleOAuthConfig==='function'&&typeof mailState!=='undefined'){
  renderGoogleOAuthConfig(mailState.googleOAuth);
 }
 if(typeof updateMailProviderFields==='function'){
  updateMailProviderFields();
 }
}
async function loadAuthState(signal){
 const data=await api('/api/auth/me',undefined,undefined,{signal});
 state.auth=data||{auth_enforced:true,authenticated:false,user:null,permissions:{}};
 return state.auth;
}
async function refreshWorkspaceModels(signal){
 const models=await api('/api/workspace/models',undefined,undefined,{signal});
 syncLocalModelUI({...models,shared_models:models.shared_models||[],api_models:models.api_models||[],default_api_model:models.default_api_model||''});
 if(canAccessArchive())syncScanComputeSelects(models.scan_preferences);
 const connEl=$('connection');
 connEl.textContent=canAccessArchive()?'Sistem bağlı':'Anonim Mod';
 connEl.dataset.state='connected';
}
async function refreshPublicSystemInfo(){
 const connEl=$('connection');
 try{
  await refreshWorkspaceModels();
  const upd=$('updated-at');
  if(upd)upd.textContent='Anonim oturum · '+new Date().toLocaleTimeString('tr-TR',{hour:'2-digit',minute:'2-digit'});
 }catch{
  if(connEl){connEl.textContent='Bağlantı hatası';connEl.dataset.state='error';}
 }
}
function setInspectionMode(session){
 const banner=$('chat-inspection-banner');
 const titleEl=$('chat-inspection-title');
 const metaEl=$('chat-inspection-meta');
 const queryInput=$('query'),attachTrig=$('composer-attach-trigger'),thinkToggle=$('chat-think-toggle'),renameBtn=$('rename-chat-btn');
 if(session&&(session.is_read_only||session.is_foreign_owner)){
  state.activeInspectionSession=session;
  const ownerName=session.owner_full_name||(session.is_anonymous_owner?'Anonim Oturum':'Kullanıcı');
  const ownerEmail=session.owner_email?(session.owner_email):'Anonimsiz kayıt';
  const readOnly=Boolean(session.is_read_only);
  if(titleEl)titleEl.textContent=readOnly?'Yönetici İnceleme Modu (Salt Okunur)':'Yönetici Müdahale Modu (Tam Yetkili)';
  if(metaEl)metaEl.textContent=`Sahip: ${ownerName} (${ownerEmail}) · ${session.title||'Sohbet'}`;
  if(banner)banner.hidden=false;
  if(renameBtn)renameBtn.hidden=readOnly;
  if(queryInput)queryInput.disabled=false;
  if(attachTrig)attachTrig.disabled=false;
  if(thinkToggle)syncChatThinkControl();
 }else{
  state.activeInspectionSession=null;
  if(banner)banner.hidden=true;
  if(queryInput)queryInput.disabled=false;
  if(attachTrig)attachTrig.disabled=false;
  if(thinkToggle)syncChatThinkControl();
 }
 updateComposerSubmitState();
}
async function switchAccountCleanly({forceView='research'}={}){
 if(state.activeAbortController){try{state.activeAbortController.abort('account_switch');}catch{}}
 state.chatBusy=false;
 resetActiveQueryTracking();
 clearPendingPftTask();
 setActiveSessionId(null);
 state.activeInspectionSession=null;
 state.documents=[];
 state.sharedModels=[];
 state.orgProfiles=[];
 state.chatSessions=[];
 state.attachedFiles=[];
 state.adminUsers=[];
 state.adminChats=[];
 if(typeof resetMailAssistantState==='function')resetMailAssistantState();
 if(typeof resetVaultState==='function')resetVaultState();
 setInspectionMode(null);
 renderComposerAttachments();
 startNewChat({focus:false});
 applyPermissionUI();
 if(!canAccessArchive()){
  stopLiveProgressStream();
  if(opsState.timerId){clearTimeout(opsState.timerId);opsState.timerId=null;}
  if(jobsState.timerId){clearTimeout(jobsState.timerId);jobsState.timerId=null;}
  liveBannerState.opsData=null;
  liveBannerState.jobsData=null;
  renderLiveActivityBanner();
  show('research');
  await Promise.all([
   loadChatSessions({restoreActive:false}).catch(()=>{}),
   refreshPublicSystemInfo().catch(()=>{})
  ]);
  return;
 }
 await Promise.allSettled([
  show(forceView&&titles[forceView]?forceView:'research'),
  loadChatSessions(),
  refreshWorkspaceModels()
 ]);
 syncLiveProgressScope();
}
async function handleAuthLoginSubmit(event){
 event.preventDefault();
 const emailEl=$('auth-email'),pwEl=$('auth-password'),errEl=$('auth-error'),btn=$('auth-submit-btn');
 const email=(emailEl?.value||'').trim(),password=pwEl?.value||'';
 if(!email||!password)return;
 if(errEl){errEl.textContent='';errEl.hidden=true;}
 if(btn)btn.disabled=true;
 try{
  const data=await api('/api/auth/login',{email,password});
  state.auth=data;
  if(pwEl)pwEl.value='';
  closeAuthDialog();
  await switchAccountCleanly({forceView:'research'});
  openSharedModelLink();
  notice(`Hoş geldiniz, ${(data.user&&data.user.full_name)||email}.`);
 }catch(error){
  if(errEl){
   errEl.textContent=userFacingIssue(error&&error.message?error.message:'Giriş yapılamadı.');
   errEl.hidden=false;
  }
 }finally{
  if(btn)btn.disabled=false;
 }
}
async function handleProfilePasswordSubmit(event){
 event.preventDefault();
 const curEl=$('profile-current-password'),newEl=$('profile-new-password'),confEl=$('profile-confirm-password');
 const fb=$('profile-pw-feedback'),btn=$('profile-pw-submit-btn');
 const currentPassword=curEl?.value||'',newPassword=newEl?.value||'',confirmPassword=confEl?.value||'';
 setInlineFeedback(fb,'');
 if(newPassword.length<6){
  setInlineFeedback(fb,'Yeni şifre en az 6 karakter olmalıdır.','error');
  return;
 }
 if(newPassword!==confirmPassword){
  setInlineFeedback(fb,'Yeni şifre ve tekrarı eşleşmiyor.','error');
  return;
 }
 if(btn)btn.disabled=true;
 try{
  await api('/api/auth/change-password',{current_password:currentPassword,new_password:newPassword});
  if(curEl)curEl.value='';
  if(newEl)newEl.value='';
  if(confEl)confEl.value='';
  setInlineFeedback(fb,'Şifreniz başarıyla güncellendi.','ok');
 }catch(error){
  setInlineFeedback(fb,error&&error.message?error.message:'Şifre güncellenemedi.','error');
 }finally{
  if(btn)btn.disabled=false;
 }
}
async function handleLogoutClick(){
 const btn=$('profile-logout-btn');
 if(btn)btn.disabled=true;
 try{
  const data=await api('/api/auth/logout',{});
  state.auth=data||{auth_enforced:true,authenticated:false,user:null,permissions:{}};
  closeProfileDialog();
  const adm=$('admin-dialog');
  if(adm&&adm.open)adm.close();
  await switchAccountCleanly({forceView:'research'});
  notice('Oturum kapatıldı.');
 }catch(error){
  notice(error.message||'Oturum kapatılamadı.',true);
 }finally{
  if(btn)btn.disabled=false;
 }
}
function switchAdminTab(tabName){
 const valid=['users','chats','feedback','development','oauth'].includes(tabName)?tabName:'users';
 const map={
  users:{btn:$('admin-tab-users-btn'),panel:$('admin-panel-users')},
  chats:{btn:$('admin-tab-chats-btn'),panel:$('admin-panel-chats')},
  development:{btn:$('admin-tab-development-btn'),panel:$('admin-panel-development')},
  feedback:{btn:$('admin-tab-feedback-btn'),panel:$('admin-panel-feedback')},
  oauth:{btn:$('admin-tab-oauth-btn'),panel:$('admin-panel-oauth')}
 };
 Object.entries(map).forEach(([key,pair])=>{
  const isAct=key===valid;
  if(pair.btn){
   pair.btn.classList.toggle('is-active',isAct);
   pair.btn.setAttribute('aria-selected',String(isAct));
   pair.btn.tabIndex=isAct?0:-1;
  }
  if(pair.panel)pair.panel.hidden=!isAct;
 });
 $('admin-dialog').querySelector('.management-content').scrollTop=0;
}
const issueLabels={wrong_document:'Yanlış belge',wrong_value:'Yanlış değer',incomplete_answer:'Eksik cevap'};
let feedbackTarget=null, feedbackQueueRequest=0, feedbackBefore=null;
function openAnswerFeedback(sessionId,messageId){
 if(state.activeSessionId!==sessionId)return;
 feedbackTarget={sessionId,messageId};
 const form=$('answer-feedback-form');form.reset();
 form.querySelector('[type="submit"]').disabled=false;
 setInlineFeedback($('answer-feedback-result'),'');
 $('answer-feedback-dialog').showModal();
}
async function sendAnswerFeedback(event){
 event.preventDefault();
 const target=feedbackTarget;
 if(!target)return;
 const button=event.currentTarget.querySelector('[type="submit"]');button.disabled=true;
 try{
  const result=await api(`/api/chats/${encodeURIComponent(target.sessionId)}/messages/${target.messageId}/feedback`,{
   category:$('answer-feedback-category').value,note:$('answer-feedback-note').value.trim()
  });
  if(feedbackTarget!==target)return;
  $('answer-feedback-dialog').close();
  notice(result.created?'Bildirim incelemeye gönderildi.':'Bu sorun türü için daha önce bildirim gönderilmiş.');
 }catch(error){
  if(feedbackTarget===target)setInlineFeedback($('answer-feedback-result'),error.message,'error');
 }finally{if(feedbackTarget===target)button.disabled=false;}
}
function renderFeedbackReview(report){
 const card=document.createElement('article');card.className='admin-card';
 const title=document.createElement('h3');title.textContent=issueLabels[report.category];card.append(title);
 const context=document.createElement('details'),summary=document.createElement('summary');summary.textContent='Soru ve yanıtı incele';
 const paragraph=text=>{const p=document.createElement('p');p.className='admin-feedback-detail';p.textContent=text;return p;};
 context.append(summary,paragraph(report.question),paragraph(report.answer));card.append(context);
 if(report.note)card.append(paragraph(report.note));
 if(report.status!=='pending'){
  if(report.evaluation_question)card.append(paragraph(report.evaluation_question));
  if(report.expected_answer)card.append(paragraph(report.expected_answer));
  if(report.expected_doc_id)card.append(paragraph(`Beklenen belge #${report.expected_doc_id}`));
  return card;
 }
 const form=document.createElement('form');form.className='feedback-form';
 const addField=(text,field,key)=>{
  const label=document.createElement('label');field.id=`feedback-${key}-${report.id}`;label.htmlFor=field.id;label.textContent=text;
  form.append(label,field);
 };
 const question=document.createElement('textarea');question.rows=2;question.maxLength=12000;question.required=true;question.value=report.question;
 addField('Değerlendirme sorusu',question,'question');
 const expectedAnswer=document.createElement('textarea');expectedAnswer.rows=3;expectedAnswer.maxLength=6000;expectedAnswer.required=report.category!=='wrong_document';
 addField(expectedAnswer.required?'Beklenen doğru yanıt':'Beklenen doğru yanıt (isteğe bağlı)',expectedAnswer,'answer');
 const sources=document.createElement('select');sources.required=report.category==='wrong_document';
 const addSources=items=>{
  for(const item of items){
   const id=String(item.id??item.doc_id);
   if(!Array.from(sources.options).some(opt=>opt.value===id)){
    sources.append(new Option(`${item.file_name}${item.folder?' · '+item.folder:''} (#${id})`,id));
   }
  }
 };
 sources.append(new Option('Belge seçin',''));addSources(report.sources||[]);
 addField(sources.required?'Beklenen belge':'Beklenen belge (isteğe bağlı)',sources,'document');
 const sourceSearch=document.createElement('div');sourceSearch.className='admin-feedback-search';
 const query=document.createElement('input');query.type='search';query.maxLength=150;query.placeholder='Arşivde dosya adı';query.setAttribute('aria-label','Arşivde dosya adı ara');
 const search=document.createElement('button');search.type='button';search.className='button secondary';search.textContent='Belge ara';
 const status=document.createElement('p');status.className='auth-feedback';status.setAttribute('role','status');status.hidden=true;
 search.addEventListener('click',async()=>{
  const text=query.value.trim();
  if(text.length<2){setInlineFeedback(status,'En az iki karakter yazın.','error');return;}
  search.disabled=true;
  try{
   const results=await api(`/api/admin/answer-feedback/documents?q=${encodeURIComponent(text)}`);
   addSources(results);setInlineFeedback(status,results.length?'Bulunan dosyalar seçeneklere eklendi.':'Eşleşen belge bulunamadı.');
  }catch(error){setInlineFeedback(status,error.message,'error');}
  finally{search.disabled=false;}
 });
 query.addEventListener('keydown',event=>{if(event.key==='Enter'){event.preventDefault();search.click();}});
 sourceSearch.append(query,search);form.append(sourceSearch);
 const actions=document.createElement('div');actions.className='admin-feedback-actions';
 const approve=document.createElement('button');approve.type='submit';approve.className='button';approve.textContent='Onayla ve değerlendirmeye ekle';
 const reject=document.createElement('button');reject.type='button';reject.className='button secondary';reject.textContent='Reddet';
 const review=async decision=>{
  approve.disabled=true;reject.disabled=true;
  try{
   const payload=decision==='approved'?{decision,question:question.value.trim(),expected_answer:expectedAnswer.value.trim(),
    expected_doc_id:sources.value?Number(sources.value):null}:{decision};
   await api(`/api/admin/answer-feedback/${report.id}/review`,payload);
   await loadAdminFeedback();
   setInlineFeedback($('admin-feedback-result'),decision==='approved'?'Bildirim değerlendirme setine eklendi.':'Bildirim reddedildi.','ok');
  }catch(error){setInlineFeedback(status,error.message,'error');}
  finally{approve.disabled=false;reject.disabled=false;}
 };
 form.addEventListener('submit',event=>{event.preventDefault();review('approved');});
 reject.addEventListener('click',()=>review('rejected'));
 actions.append(approve,reject);form.append(actions,status);card.append(form);return card;
}
const incidentLabels={
 validation_failed:'Doğrulama sorunu',answer_failed:'Yanıt tamamlanamadı',answer_partial:'Kısmi yanıt',
 tool_failed:'Araç çalışırken hata oluştu',stream_failed:'Yanıt akışında hata',stream_interrupted:'Yanıt akışı yarıda kaldı'
};
async function loadIssues(payload){
 const status=$('review-status');
 try{
  const items=await api('/api/admin/nightly/issues',payload);
  $('review-list').replaceChildren(...items.map(item=>{
   const li=document.createElement('li');li.textContent='#'+item.id+' · '+item.description;return li;
  }));
  if(payload){$('review-form').reset();status.textContent='Gece sırasına eklendi.';}
 }catch(e){status.textContent=e.message;}
}
async function loadNightly(){
 const fields=$('nightly-fields'), model=$('nightly-model');
 fields.disabled=true;
 try{
  const {settings,models,report,worker}=await api('/api/admin/nightly');
  model.replaceChildren(new Option('CLI varsayılanı',''));
  const fallback=$('nightly-fallback');
  fallback.replaceChildren(new Option('Kullanma',''));
  for(const name of new Set([...models,settings.model,settings.fallback].filter(Boolean))){
   model.add(new Option(name,name));fallback.add(new Option(name,name));
  }
  for(const [key,value] of Object.entries(settings))$('nightly-'+key).value=value;
  model.onchange=()=>{
   const effort=$('nightly-effort'), match=model.value.match(/-(low|medium|high|xhigh)$/);
   effort.disabled=Boolean(match);
   if(match)effort.value=match[1]==='xhigh'?'high':match[1];
  };
  model.onchange();
  fields.disabled=false;
  $('nightly-result').textContent=worker?'Son görev kontrolü · '+worker.checked:'Zamanlayıcı henüz doğrulanmadı.';
  const labels={cooldown:'5 saatlik ara',planning:'Plan hazırlanıyor',testing:'Sınanıyor',complete:'Tamamlandı',failed:'Çalışma hatası',
   no_incidents:'Kayıt yok',no_reproduction:'Hata yeniden üretilemedi',review:'Yama incelemeye hazır',
   planned:'Plan hazır',rejected:'Yama reddedildi',not_reproduced:'Hata yeniden üretilemedi'};
  Object.assign(labels,{queued:'Sırada',approved:'Şef onayladı',pending:'Tekrar denenecek',reviewing:'Şef inceliyor',working:'İşçi çalışıyor',planned:'Plan hazır',blocked:'İnceleme gerekiyor'});
  const rows=report?[report.day+' · '+(labels[report.status]||report.status),...Object.entries(report.counts).map(([k,n])=>(incidentLabels[k]||issueLabels[k]||'Diğer')+' · '+n)]:['Henüz rapor yok.'];
  for(const [i,job] of (report?.issues||[]).entries()){
   rows.push((i+1)+'. '+job.title+' · '+(labels[job.state]||job.state),job.diagnosis||'',job.plan||'',job.worker_report||'',job.review||'');
  }
  if(report?.limitations?.length)rows.push('İnceleme sınırlamaları',...report.limitations);
  if(report?.fallback_used)rows.push('Yedek model · '+report.fallback_used);
  if(report?.error)rows.push(({ModelUnavailable:'Seçilen CLI modeline erişilemiyor.',LoginRequired:'CLI oturumu gerekiyor.'})[report.error]||report.error);
  if(report?.diagnosis)rows.push(report.diagnosis);
  if(worker?.error)rows.push('CLI model listesi alınamadı. Sunucu oturumunu kontrol edin.');
  for(const [key,item] of Object.entries(report?.experiments||{})){
   rows.push((key==='numbers'?'Sayısal doğrulama':'Belge kodu')+' · '+labels[item.state],
     'Geçen testler '+item.passed+'/'+item.total+(item.after==null?'':' → '+item.after+'/'+item.total),item.plan||'');
  }
  $('nightly-report').textContent=rows.join('\n');
 }catch(e){$('nightly-result').textContent=e.message;}
}
let incidentRequest=0, incidentBefore=null;
function renderChatIncident(item){
 const card=document.createElement('article');card.className='admin-card';
 const title=document.createElement('strong');title.textContent=incidentLabels[item.kind]||'Sohbet sorunu';
 const meta=document.createElement('p');meta.className='muted small';
 meta.textContent=[new Date(item.created_at).toLocaleString('tr-TR'),item.task_id,item.reviewed_at?'İncelendi':''].filter(Boolean).join(' · ');
 card.append(title,meta);
 const actions=document.createElement('div');actions.className='admin-feedback-actions';
 if(item.session_id){
  const open=document.createElement('button');open.type='button';open.className='button secondary';open.textContent='Sohbeti incele';
  open.addEventListener('click',()=>openAdminInspectChat(item.session_id));actions.append(open);
 }
 if(!item.reviewed_at){
  const review=document.createElement('button');review.type='button';review.className='button secondary';review.textContent='İncelendi olarak işaretle';
  review.addEventListener('click',async()=>{
   review.disabled=true;
   try{await api(`/api/admin/chat-incidents/${item.id}/review`,{});await loadAdminIncidents();}
   catch(error){setInlineFeedback($('admin-incidents-result'),error.message,'error');review.disabled=false;}
  });
  actions.append(review);
 }
 card.append(actions);
 return card;
}
async function loadAdminIncidents({more=false}={}){
 const request=++incidentRequest,list=$('admin-incidents-list'),button=$('admin-incidents-more');
 const params=new URLSearchParams({state:$('admin-incidents-filter').value});
 if(more&&incidentBefore)params.set('before',String(incidentBefore));
 button.disabled=true;
 setInlineFeedback($('admin-incidents-result'),'');
 if(!more){list.textContent='Sorun kayıtları yükleniyor…';incidentBefore=null;button.hidden=true;}
 try{
  const data=await api(`/api/admin/chat-incidents?${params}`);
  if(request!==incidentRequest)return;
  if(!more)list.replaceChildren();
  if(!data.items.length&&!more)list.textContent='Bu durumda otomatik sorun kaydı yok.';
  for(const item of data.items)list.append(renderChatIncident(item));
  incidentBefore=data.next_before;
  button.hidden=!incidentBefore;
 }catch(error){
  if(request===incidentRequest){
   if(!more)list.replaceChildren();
   setInlineFeedback($('admin-incidents-result'),error.message,'error');
  }
 }finally{if(request===incidentRequest)button.disabled=false;}
}
async function loadAdminFeedback({more=false}={}){
 const request=++feedbackQueueRequest, list=$('admin-feedback-list'), moreButton=$('admin-feedback-more');
 const params=new URLSearchParams({status:$('admin-feedback-filter').value});
 if(more&&feedbackBefore)params.set('before',String(feedbackBefore));
 moreButton.disabled=true;
 if(!more){list.textContent='Bildirimler yükleniyor…';feedbackBefore=null;}
 try{
  const data=await api(`/api/admin/answer-feedback?${params}`);
  if(request!==feedbackQueueRequest)return;
  if(!more)list.replaceChildren();
  if(!data.reports.length&&!more)list.textContent='Bu durumda bildirim yok.';
  for(const report of data.reports)list.append(renderFeedbackReview(report));
  feedbackBefore=data.next_before;moreButton.hidden=!feedbackBefore;
 }catch(error){if(request===feedbackQueueRequest)setInlineFeedback($('admin-feedback-result'),error.message,'error');}
 finally{if(request===feedbackQueueRequest)moreButton.disabled=false;}
}
function syncAdminChatUserFilter(){
 const sel=$('admin-chats-user-filter');
 if(!sel)return;
 const prev=sel.value;
 sel.replaceChildren(new Option('Tüm kullanıcılar',''),new Option('Anonim ziyaretçiler','__anonymous__'));
 (state.adminUsers||[]).forEach(u=>{
  sel.append(new Option(`${u.full_name||u.email} (${u.email})`,String(u.id)));
 });
 if(Array.from(sel.options).some(o=>o.value===prev))sel.value=prev;
}
function renderAdminUsersList(){
 const host=$('admin-users-list');
 if(!host)return;
 host.replaceChildren();
 const users=Array.isArray(state.adminUsers)?state.adminUsers:[];
 if(!users.length){
  const p=document.createElement('p');p.className='muted small';p.textContent='Kayıtlı kullanıcı bulunamadı.';
  host.append(p);
  return;
 }
 const currentUserId=state.auth?.user?.id||'';
 const activeAdminCount=users.filter(u=>u.role==='admin'&&u.is_active!==false).length;
 users.forEach(u=>{
  const isSelf=u.id===currentUserId;
  const isAdmin=u.role==='admin';
  const isActive=u.is_active!==false;
  const row=document.createElement('div');row.className='admin-user-row';
  const main=document.createElement('div');main.className='admin-row-main';
  const info=document.createElement('div');info.className='admin-row-info';
  const titleRow=document.createElement('div');titleRow.className='admin-row-title';
  const nameStrong=document.createElement('strong');nameStrong.textContent=u.full_name||u.email;
  const roleBadge=document.createElement('span');roleBadge.className='role-badge '+(isAdmin?'is-admin':'is-user');
  roleBadge.textContent=isAdmin?'Yönetici':'Kullanıcı';
  const stBadge=document.createElement('span');stBadge.className='status-pill-mini '+(isActive?'is-active':'is-passive');
  stBadge.textContent=isActive?'Aktif':'Pasif';
  titleRow.append(nameStrong,roleBadge,stBadge);
  const subParts=[u.email,`${number(u.chat_count||0)} sohbet`,u.last_login_at?`Son giriş: ${formatShortTime(u.last_login_at)}`:'Henüz giriş yok'];
  const subEl=document.createElement('span');subEl.className='admin-row-sub';subEl.textContent=subParts.join(' · ');
  info.append(titleRow,subEl);

  const actions=document.createElement('div');actions.className='admin-row-actions';
  const viewChatsBtn=document.createElement('button');viewChatsBtn.type='button';viewChatsBtn.className='button secondary small-cta';
  viewChatsBtn.textContent='Sohbetleri';
  viewChatsBtn.addEventListener('click',()=>{
   syncAdminChatUserFilter();
   const sel=$('admin-chats-user-filter');
   if(sel)sel.value=String(u.id);
   switchAdminTab('chats');
   loadAdminChats().catch(()=>{});
  });

  const editPanel=document.createElement('form');editPanel.className='admin-user-edit-panel';editPanel.hidden=true;
  const editGrid=document.createElement('div');editGrid.className='admin-user-edit-grid';
  const nameField=document.createElement('div');nameField.className='auth-field';
  const nameLbl=document.createElement('label');nameLbl.textContent='Ad Soyad';
  const nameIn=document.createElement('input');nameIn.type='text';nameIn.required=true;nameIn.maxLength=120;nameIn.value=u.full_name||'';
  nameField.append(nameLbl,nameIn);
  const pwField=document.createElement('div');pwField.className='auth-field';
  const pwLbl=document.createElement('label');pwLbl.textContent='Yeni Şifre (isteğe bağlı)';
  const pwIn=document.createElement('input');pwIn.type='password';pwIn.minLength=6;pwIn.maxLength=128;pwIn.placeholder='Değiştirmek için yazın';
  pwField.append(pwLbl,pwIn);
  const roleField=document.createElement('div');roleField.className='auth-field';
  const roleLbl=document.createElement('label');roleLbl.textContent='Yetki Rolü';
  const roleSel=document.createElement('select');
  roleSel.append(new Option('Kullanıcı','user'),new Option('Yönetici','admin'));
  roleSel.value=isAdmin?'admin':'user';
  const lastAdmin=isAdmin&&activeAdminCount<=1;
  roleSel.disabled=isSelf||lastAdmin;
  if(roleSel.disabled)roleSel.title=isSelf?'Kendi rolünüzü değiştiremezsiniz.':'Son etkin yöneticinin rolü düşürülemez.';
  roleField.append(roleLbl,roleSel);
  editGrid.append(nameField,pwField,roleField);
  const editFb=document.createElement('div');editFb.className='auth-feedback';editFb.hidden=true;
  const editActs=document.createElement('div');editActs.className='admin-row-actions';
  const saveEditBtn=document.createElement('button');saveEditBtn.type='submit';saveEditBtn.className='button small-cta';saveEditBtn.textContent='Kaydet';
  const cancelEditBtn=document.createElement('button');cancelEditBtn.type='button';cancelEditBtn.className='button secondary small-cta';cancelEditBtn.textContent='İptal';
  cancelEditBtn.addEventListener('click',()=>{editPanel.hidden=true;setInlineFeedback(editFb,'');});
  editActs.append(saveEditBtn,cancelEditBtn);
  editPanel.append(editGrid,editFb,editActs);
  editPanel.addEventListener('submit',async e=>{
   e.preventDefault();
   setInlineFeedback(editFb,'');
   const body={full_name:nameIn.value.trim()};
   if(pwIn.value)body.new_password=pwIn.value;
   if(!roleSel.disabled)body.role=roleSel.value;
   saveEditBtn.disabled=true;
   try{
    await api(`/api/admin/users/${encodeURIComponent(u.id)}`,body,'PATCH');
    editPanel.hidden=true;
    await loadAdminUsers();
    notice('Kullanıcı bilgileri güncellendi.');
   }catch(err){
    setInlineFeedback(editFb,err.message||'Güncellenemedi.','error');
   }finally{
    saveEditBtn.disabled=false;
   }
  });

  const editBtn=document.createElement('button');editBtn.type='button';editBtn.className='button secondary small-cta';
  editBtn.textContent='Düzenle';
  editBtn.addEventListener('click',()=>{
   editPanel.hidden=!editPanel.hidden;
   if(!editPanel.hidden)nameIn.focus();
  });

  const toggleBtn=document.createElement('button');toggleBtn.type='button';toggleBtn.className='button secondary small-cta';
  toggleBtn.textContent=isActive?'Pasif Yap':'Aktif Yap';
  toggleBtn.disabled=isSelf;
  if(isSelf)toggleBtn.title='Kendi hesabınızı pasifleştiremezsiniz.';
  toggleBtn.addEventListener('click',async()=>{
   toggleBtn.disabled=true;
   try{
    await api(`/api/admin/users/${encodeURIComponent(u.id)}`,{is_active:!isActive},'PATCH');
    await loadAdminUsers();
    notice(isActive?'Kullanıcı pasifleştirildi.':'Kullanıcı aktifleştirildi.');
   }catch(err){
    notice(err.message||'İşlem başarısız.',true);
    toggleBtn.disabled=false;
   }
  });

  const delBtn=document.createElement('button');delBtn.type='button';delBtn.className='button secondary danger-ghost small-cta';
  delBtn.textContent='Sil';
  delBtn.disabled=isSelf||lastAdmin;
  if(delBtn.disabled)delBtn.title=isSelf?'Kendi hesabınızı silemezsiniz.':'Son yönetici silinemez.';
  delBtn.addEventListener('click',async()=>{
   if(!window.confirm(`"${u.full_name||u.email}" kullanıcısını kalıcı olarak silmek istiyor musunuz?`))return;
   delBtn.disabled=true;
   try{
    await api(`/api/admin/users/${encodeURIComponent(u.id)}`,undefined,'DELETE');
    await loadAdminUsers();
    notice('Kullanıcı silindi.');
   }catch(err){
    notice(err.message||'Kullanıcı silinemedi.',true);
    delBtn.disabled=false;
   }
  });

  actions.append(viewChatsBtn,editBtn,toggleBtn,delBtn);
  main.append(info,actions);
  row.append(main,editPanel);
  host.append(row);
 });
}
async function loadAdminUsers(){
 if(!isAdminUser())return[];
 const users=await api('/api/admin/users');
 state.adminUsers=Array.isArray(users)?users:[];
 renderAdminUsersList();
 syncAdminChatUserFilter();
 return state.adminUsers;
}
async function handleAdminCreateUserSubmit(event){
 event.preventDefault();
 const nameEl=$('admin-new-fullname'),emailEl=$('admin-new-email'),pwEl=$('admin-new-password'),roleEl=$('admin-new-role');
 const fb=$('admin-user-feedback'),btn=$('admin-create-user-btn');
 setInlineFeedback(fb,'');
 const fullName=(nameEl?.value||'').trim(),email=(emailEl?.value||'').trim(),password=pwEl?.value||'',role=roleEl?roleEl.value:'user';
 if(!fullName||!email||password.length<6){
  setInlineFeedback(fb,'Ad soyad, geçerli e-posta ve en az 6 karakter şifre gereklidir.','error');
  return;
 }
 if(btn)btn.disabled=true;
 try{
  await api('/api/admin/users',{full_name:fullName,email,password,role});
  if(nameEl)nameEl.value='';
  if(emailEl)emailEl.value='';
  if(pwEl)pwEl.value='';
  if(roleEl)roleEl.value='user';
  setInlineFeedback(fb,'Yeni kullanıcı oluşturuldu.','ok');
  await loadAdminUsers();
 }catch(err){
  setInlineFeedback(fb,err.message||'Kullanıcı oluşturulamadı.','error');
 }finally{
  if(btn)btn.disabled=false;
 }
}
function renderAdminChatsList(){
 const host=$('admin-chats-list');
 if(!host)return;
 host.replaceChildren();
 const chats=Array.isArray(state.adminChats)?state.adminChats:[];
 if(!chats.length){
  const p=document.createElement('p');p.className='muted small';p.textContent='Filtreye uyan sohbet bulunamadı.';
  host.append(p);
  return;
 }
 chats.forEach(c=>{
  const row=document.createElement('div');row.className='admin-chat-row';
  const main=document.createElement('div');main.className='admin-row-main';
  const info=document.createElement('div');info.className='admin-row-info';
  const titleRow=document.createElement('div');titleRow.className='admin-row-title';
  const titleStrong=document.createElement('strong');titleStrong.textContent=c.title||'Yeni sohbet';
  const ownerBadge=document.createElement('span');
  ownerBadge.className='role-badge '+(c.is_anonymous_owner?'':(c.owner_role==='admin'?'is-admin':'is-user'));
  ownerBadge.textContent=c.is_anonymous_owner?'Anonim':(c.owner_full_name||c.owner_email||'Kullanıcı');
  titleRow.append(titleStrong,ownerBadge);
  const subParts=[
   c.owner_email||(c.is_anonymous_owner?'Anonim oturum':''),
   `${number(c.message_count||0)} mesaj`,
   formatShortTime(c.updated_at)
  ].filter(Boolean);
  const subEl=document.createElement('span');subEl.className='admin-row-sub';subEl.textContent=subParts.join(' · ');
  info.append(titleRow,subEl);
  if(c.preview){
   const prev=document.createElement('p');prev.className='admin-chat-preview';prev.textContent=c.preview;
   info.append(prev);
  }
  const actions=document.createElement('div');actions.className='admin-row-actions';
  const inspectBtn=document.createElement('button');inspectBtn.type='button';inspectBtn.className='button secondary small-cta';
  inspectBtn.textContent='İncele';
  inspectBtn.addEventListener('click',()=>{openAdminInspectChat(c.id).catch(()=>{});});
  const delBtn=document.createElement('button');delBtn.type='button';delBtn.className='button secondary danger-ghost small-cta';
  delBtn.textContent='Sil';
  delBtn.addEventListener('click',async()=>{
   if(!window.confirm(`"${c.title||'Bu sohbet'}" oturumunu kalıcı olarak silmek istiyor musunuz?`))return;
   delBtn.disabled=true;
   try{
    await api(`/api/chats/${encodeURIComponent(c.id)}`,undefined,'DELETE');
    if(state.activeSessionId===c.id){
     if(state.chatBusy)state.chatBusy=false;
     startNewChat({focus:false});
    }
    await Promise.all([loadAdminChats(),loadChatSessions().catch(()=>{})]);
    notice('Sohbet silindi.');
   }catch(err){
    notice(err.message||'Sohbet silinemedi.',true);
    delBtn.disabled=false;
   }
  });
  actions.append(inspectBtn,delBtn);
  main.append(info,actions);
  row.append(main);
  host.append(row);
 });
}
async function loadAdminChats(){
 if(!isAdminUser())return[];
 const q=($('admin-chats-search')?.value||'').trim();
 const uid=$('admin-chats-user-filter')?.value||'';
 const qs=new URLSearchParams({limit:'200'});
 if(q)qs.set('q',q);
 if(uid)qs.set('user_id',uid);
 const list=await api('/api/admin/chats?'+qs.toString());
 state.adminChats=Array.isArray(list)?list:[];
 renderAdminChatsList();
 return state.adminChats;
}
async function loadAdminOAuthConfig(){
 if(!isAdminUser())return null;
 const cfg=await api('/api/mail/google/oauth/config');
 mailState.googleOAuth=cfg;
 renderGoogleOAuthConfig(cfg);
 return cfg;
}
async function openAdminDialog(tab='users'){
 if(!isAdminUser()){
  openAuthDialog('Yönetici paneli yalnızca yönetici yetkisiyle açılabilir.');
  return;
 }
 closeProfileDialog();
 const sheet=$('settings-sheet');
 if(sheet&&sheet.open)sheet.close();
 const wm=$('workspace-menu');
 if(wm&&wm.open)wm.close();
 const dlg=$('admin-dialog');
 if(!dlg)return;
 switchAdminTab(tab);
 setInlineFeedback($('admin-user-feedback'),'');
 setInlineFeedback($('mail-google-admin-feedback'),'');
 if(!dlg.open)dlg.showModal();
 await loadAdminUsers().catch(err=>notice(err.message,true));
 if(tab==='chats'){
  await loadAdminChats().catch(err=>notice(err.message,true));
 }else if(tab==='feedback'){
  await Promise.all([loadAdminFeedback(),loadAdminIncidents()]);
 }else if(tab==='oauth'){
  await loadAdminOAuthConfig().catch(err=>setInlineFeedback($('mail-google-admin-feedback'),err.message,'error'));
 }else{
  loadAdminOAuthConfig().catch(()=>{});
 }
}
async function openAdminInspectChat(sessionId){
 if(state.chatBusy){notice('Devam eden yanıt tamamlanırken sohbet değiştirilemez.',true);return;}
 try{
  const session=await api(`/api/admin/chats/${encodeURIComponent(sessionId)}`);
  const adm=$('admin-dialog');
  if(adm&&adm.open)adm.close();
  show('research');
  await renderSessionIntoThread(session,{readOnly:Boolean(session.is_read_only)});
 }catch(error){
  notice(error.message||'Sohbet yüklenemedi.',true);
 }
}
let startupPending=false;
function dismissAppSplash(){
 document.body.classList.remove('is-booting');
 const splash=$('app-splash');
 if(!splash||splash.dataset.dismissed==='1')return;
 splash.dataset.dismissed='1';
 splash.classList.add('is-hidden');
 setTimeout(()=>{splash.hidden=true;},240);
}
async function bootstrapApp(){
 if(startupPending)return;
 startupPending=true;
 const splash=$('app-splash');
 const title=$('app-splash-title');
 const subtitle=$('app-splash-detail');
 const retry=$('app-splash-retry');
 const controller=new AbortController();
 const signal=controller.signal;
 const timeout=setTimeout(()=>controller.abort(),20000);
 splash.dataset.state='loading';
 retry.hidden=true;
 title.textContent='İstanbulzemin hazırlanıyor';
 subtitle.textContent='Oturum kontrol ediliyor…';
 try{
  await loadAuthState(signal);
  applyPermissionUI();
  const initialHash=location.hash.slice(1)||'research';
  const targetView=(!titles[initialHash]||ARCHIVE_GATED_VIEWS.has(initialHash)&&!canAccessArchive())?'research':initialHash;
  show(targetView,{load:false});
  subtitle.textContent=targetView==='research'
   ? 'Sohbetler ve model seçenekleri yükleniyor…'
   : titles[targetView][0]+' hazırlanıyor…';
  await Promise.all([
   refreshWorkspaceModels(signal),
   loadChatSessions({restoreActive:true,signal}),
   loadViewData(targetView,signal)
  ]);
  dismissAppSplash();
  syncLiveProgressScope();
  openSharedModelLink();
 }catch(error){
  const timedOut=signal.aborted;
  controller.abort();
  splash.dataset.state='error';
  title.textContent='Uygulama açılamadı';
  subtitle.textContent=timedOut
   ? 'Sunucu zamanında yanıt vermedi.'
   : (error.message||'Bağlantı kurulamadı.');
  retry.hidden=false;
  retry.focus({preventScroll:true});
 }finally{
  clearTimeout(timeout);
  startupPending=false;
 }
}
async function loadViewData(view,signal){
 switch(view){
  case 'archive':
  case 'analytics': return refreshDocuments(signal);
  case 'overview':
  case 'quality': return refreshSystemDetails(signal);
  case 'security': return Promise.all([refreshSystemDetails(signal),loadOrgProfiles(signal)]);
  case 'archive-ops': return refreshArchiveOperations(signal);
  case 'jobs': return Promise.all([refreshJobs(signal),refreshJobsModelPreview(undefined,signal)]);
  case 'hardware': return refreshHardwareAndCompute(false,signal);
  case 'mail': return refreshMailAssistant(signal);
  case 'vault': return refreshVaultEntries(signal);
 }
}
function show(view,{load=true}={}){
 if(!titles[view])view='research';
 if(ARCHIVE_GATED_VIEWS.has(view)&&!canAccessArchive()){
  openAuthDialog('Belge ve arşiv bölümüne erişmek için giriş yapın.');
  if(document.body.dataset.screen!=='research')show('research');
  return;
 }
 document.body.dataset.screen=view;
 document.querySelectorAll('[data-panel]').forEach(panel=>{panel.hidden=panel.dataset.panel!==view;});
 document.querySelectorAll('[data-view]').forEach(item=>{
  const active=item.dataset.view===view;
  item.classList.toggle('active',active);
  if(active)item.setAttribute('aria-current','page');
  else item.removeAttribute('aria-current');
 });
 const [crumb,title,description]=titles[view];
 $('breadcrumb').textContent=crumb;
 $('page-title').textContent=title;
 $('page-description').textContent=description;
 location.hash=view;
 renderLiveActivityBanner();
 if(!load)return;
 syncLiveProgressScope();
 return loadViewData(view).catch(error=>{
  if(document.body.dataset.screen===view)notice(error.message,true);
 });
}
const health={healthy:'Sağlıklı',partial_ocr:'OCR gerekli',empty:'Boş',corrupted:'Bozuk',encrypted:'Şifreli',unsupported:'Desteklenmiyor',access_denied:'Erişim yok'};
const confidentiality={internal:'Kurum içi',public:'Açık',confidential:'Gizli'};
function cell(text){const td=document.createElement('td');td.textContent=text;return td;}
function docRow(doc){const row=document.createElement('tr');const name=cell('');const title=document.createElement('span');title.textContent=doc.file_name;const open=document.createElement('button');open.type='button';open.className='text-button';open.append(title);open.addEventListener('click',()=>openSource(doc.id));const symbol=document.createElement('span');symbol.className='doc-symbol';symbol.setAttribute('aria-hidden','true');symbol.textContent=String(doc.extension||doc.category||'DOC').replace('.','').toUpperCase().slice(0,4);const group=document.createElement('div');group.className='doc-name';group.append(symbol,open);name.append(group);const detail=document.createElement('small');const isActPending=Boolean(doc.activation_pending||doc.vector_status==='activation_pending');const idxLabel=isActPending?(doc.searchable_version_id?'Etkinleştirme bekleniyor (önceki sürüm aranabilir)':'Etkinleştirme bekleniyor'):(doc.is_indexed?'İndeksli':'İndekslenmedi');detail.textContent=`#${doc.id} · ${idxLabel}`;name.append(detail);name.title=doc.file_path;row.append(name,cell(String(doc.category).toUpperCase()),cell(number(Math.round(doc.size_bytes/1024))+' KB'));for(const [value,label,style] of [[doc.health_status,health[doc.health_status]||doc.health_status,doc.health_status==='healthy'?'ok':'warn'],[doc.confidentiality,confidentiality[doc.confidentiality]||doc.confidentiality,doc.confidentiality==='confidential'?'secret':'']]){const td=cell('');const badge=document.createElement('span');badge.className='badge '+style;badge.textContent=label;td.append(badge);if(value===doc.health_status)td.title=doc.status_detail||'';row.append(td);}return row;}
function renderRows(target,docs,emptyMessage='Gösterilecek belge bulunamadı.'){
 target.replaceChildren();
 if(!docs.length){
  const row=document.createElement('tr');
  const td=cell(emptyMessage);
  td.colSpan=5;
  row.append(td);
  target.append(row);
 }else docs.forEach(d=>target.append(docRow(d)));
}
function renderDocuments(){
 const query=$('doc-filter').value.trim().toLocaleLowerCase('tr-TR');
 const problemOnly=$('problem-only').checked;
 const docs=state.documents.filter(d=>(d.file_name||'').toLocaleLowerCase('tr-TR').includes(query)&&(!problemOnly||d.health_status!=='healthy'));
 const pageCount=Math.max(1,Math.ceil(docs.length/25));
 state.page=Math.min(state.page,pageCount-1);
 const emptyMessage=query||problemOnly?'Bu filtreye uyan belge bulunamadı.':'Arşivde henüz belge yok. Bir klasör tarayarak belge ekleyebilirsiniz.';
 renderRows($('all-docs'),docs.slice(state.page*25,(state.page+1)*25),emptyMessage);
 renderRows($('recent-docs'),state.documents.slice(-5).reverse());
 const count=$('doc-count');
 const countLabel=number(docs.length)+' belge';
 if(count.textContent!==countLabel)count.textContent=countLabel;
 $('archive-page-count').textContent='Sayfa '+(state.page+1)+' / '+pageCount;
 $('archive-pagination').hidden=pageCount===1;
 $('prev-page').disabled=state.page===0;
 $('next-page').disabled=state.page===pageCount-1;
}

const liveBannerState={opsData:null,jobsData:null,targetView:'archive-ops'};
const liveStreamState={connected:false,abortController:null,scope:null,retryMs:1000,reconnectTimer:null,lastDocSyncAt:0,lastDocKey:''};
function renderLiveActivityBanner(){
 const banner=$('live-activity-banner');
 const livePill=$('topbar-live-progress');
 const liveFill=$('topbar-live-fill');
 const liveLbl=$('topbar-live-label');
 const livePct=$('topbar-live-pct');
 const liveMeta=$('topbar-live-meta');
 if(banner)banner.hidden=true;
 const opsData=liveBannerState.opsData;
 const jobsData=liveBannerState.jobsData;
 const worker=opsData?.worker||{};
 const activeRun=(opsData&&(opsData.active_run||(opsData.focus_run&&['discovering','running'].includes(String(opsData.focus_run.status||''))?opsData.focus_run:null)))||null;
 const pausedRun=(opsData&&(opsData.paused_run||(opsData.focus_run&&String(opsData.focus_run.status||'')==='paused'?opsData.focus_run:null)))||null;
 const isWorkerPausing=Boolean(worker.pause_requested||worker.status==='pausing');
 const isWorkerPaused=Boolean((worker.is_paused||worker.status==='paused'||pausedRun)&&!activeRun&&!isWorkerPausing);
 const sources=Array.isArray(opsData?.sources)?opsData.sources:[];
 const hasQueued=!isWorkerPaused&&(opsData?.has_queued||sources.some(s=>Number(s.pending_count||0)>0||Number(s.processing_count||0)>0));
 const opsActive=Boolean(activeRun)||hasQueued;
 const jobsActive=Boolean(jobsData&&(jobsData.is_running||jobsData.stop_requested));
 if(!opsActive&&!isWorkerPaused&&!jobsActive){
  if(livePill){livePill.hidden=true;livePill.classList.remove('is-indeterminate','is-paused');}
  if(liveMeta){liveMeta.hidden=true;liveMeta.textContent='';}
  return;
 }
 const titleEl=$('live-activity-title'),badgeEl=$('live-activity-badge'),detailEl=$('live-activity-detail');
 const fileLbl=$('live-activity-file-label'),pctEl=$('live-activity-pct'),bar=$('live-activity-progress');
 const subWrap=$('live-activity-sub-wrap'),subLbl=$('live-activity-sub-label'),subPct=$('live-activity-sub-pct'),subBar=$('live-activity-sub-progress');
 const openBtn=$('live-activity-open-btn');
 if(opsActive&&activeRun&&(activeRun.queue_state!=='waiting'||!hasQueued)){
  liveBannerState.targetView='archive-ops';
  const rKind=activeRun.run_kind_label||activeRun.run_kind||'Arşiv taraması';
  const stageLbl=(typeof opsStageLabels!=='undefined'&&opsStageLabels[activeRun.current_stage])||activeRun.current_stage||'İşleniyor';
  if(titleEl)titleEl.textContent=`${rKind} · ${stageLbl}`;
  if(badgeEl){badgeEl.textContent=isWorkerPausing?'DURAKLATILIYOR':'CANLI';badgeEl.className='tag '+(isWorkerPausing?'is-paused':'is-active');}
  const elTxt=activeRun.elapsed_seconds!=null?`Geçen süre: ${formatDurationTr(activeRun.elapsed_seconds)}`:'';
  const etaTxt=activeRun.eta_measured&&activeRun.eta_seconds!=null?`Kalan: ${formatDurationTr(activeRun.eta_seconds)}`:(activeRun.eta_note||'Ölçülüyor');
  const spdLabel=formatScanSpeedTr(activeRun.speed_files_per_sec);
  const spdTxt=spdLabel?`Hız: ${spdLabel}`:'';
  const curFileTxt=activeRun.current_file?`Dosya: ${activeRun.current_file}`:'';
  const detailLine=[curFileTxt,elTxt,spdTxt,etaTxt].filter(Boolean).join(' · ');
  if(detailEl)detailEl.textContent=detailLine;
  if(!activeRun.discovery_complete){
   if(bar)bar.removeAttribute('value');
   if(fileLbl)fileLbl.textContent=`Klasör keşfi · ${number(activeRun.discovered_files||0)} dosya bulundu`;
   if(pctEl)pctEl.textContent='Keşfediliyor…';
   if(livePill){
    livePill.hidden=false;
    livePill.classList.add('is-indeterminate');
    livePill.classList.toggle('is-paused',isWorkerPausing);
    if(liveFill)liveFill.style.width='100%';
    if(liveLbl)liveLbl.textContent=isWorkerPausing?'Duraklatılıyor':'Keşif';
    if(livePct)livePct.textContent=`${number(activeRun.discovered_files||0)} dosya`;
    const metaTxt=spdLabel?`${spdLabel} · Keşif`:'Keşfediliyor…';
    if(liveMeta){liveMeta.textContent=metaTxt;liveMeta.hidden=!metaTxt;}
    livePill.title=`${rKind} · ${number(activeRun.discovered_files||0)} dosya bulundu`+(spdTxt?` · ${spdTxt}`:'');
   }
  }else{
   const pct=Math.max(0,Math.min(100,Number(activeRun.completion_percent||0)));
   const readyCnt=Number(activeRun.succeeded_files||0)+Number(activeRun.unchanged_files||0);
   const skipCnt=Number(activeRun.skipped_files||0),failCnt=Number(activeRun.failed_files||0);
   if(bar)bar.value=pct;
   if(fileLbl)fileLbl.textContent=`${number(activeRun.processed_files||0)} / ${number(activeRun.total_files||0)} dosya (${number(readyCnt)} hazır · ${number(skipCnt)} atlanan · ${number(failCnt)} hatalı)`;
   if(pctEl)pctEl.textContent=`%${pct}`;
   if(livePill){
    livePill.hidden=false;
    livePill.classList.remove('is-indeterminate');
    livePill.classList.toggle('is-paused',isWorkerPausing);
    if(liveFill)liveFill.style.width=`${pct}%`;
    if(liveLbl)liveLbl.textContent=isWorkerPausing?'Duraklatılıyor':(activeRun.run_kind==='reconcile'?'Eşitleme':'Tarama');
    if(livePct)livePct.textContent=`%${pct}`;
    const etaShort=activeRun.eta_measured&&activeRun.eta_seconds!=null?formatDurationTr(activeRun.eta_seconds):'';
    const metaTxt=[spdLabel,etaShort].filter(Boolean).join(' · ')||(isWorkerPausing?'':'Hız ölçülüyor…');
    if(liveMeta){liveMeta.textContent=metaTxt;liveMeta.hidden=!metaTxt;}
    livePill.title=`${rKind} · %${pct} (${number(activeRun.processed_files||0)}/${number(activeRun.total_files||0)} dosya)`+(detailLine?` · ${detailLine}`:'');
   }
  }
  const cExp=Number(activeRun.chunks_expected||0),cWr=Number(activeRun.chunks_written||0);
  if(subWrap){
   if(cExp>0){
    subWrap.hidden=false;
    const vPct=Math.min(100,Math.round((cWr/cExp)*1000)/10);
    if(subLbl)subLbl.textContent=`Vektör yazımı: ${number(cWr)}/${number(cExp)} parça`;
    if(subPct)subPct.textContent=`%${vPct}`;
    if(subBar)subBar.value=vPct;
   }else{subWrap.hidden=true;}
  }
  if(openBtn)openBtn.textContent='Arşiv işlemlerine git →';
  return;
 }
 if(opsActive){
  liveBannerState.targetView='archive-ops';
  const pend=Number(opsData?.queue_count??sources.reduce((acc,s)=>acc+Number(s.pending_count||0)+Number(s.processing_count||0),0));
  if(titleEl)titleEl.textContent='Arşiv dosya kuyruğu işleniyor';
  if(badgeEl){badgeEl.textContent='CANLI';badgeEl.className='tag is-active';}
  if(detailEl)detailEl.textContent=`Sırada / işlemde ${number(pend)} dosya var.`;
  if(bar)bar.removeAttribute('value');
  if(fileLbl)fileLbl.textContent='Arka plan indeksleme sürüyor…';
  if(pctEl)pctEl.textContent='Etkin';
  if(subWrap)subWrap.hidden=true;
  if(openBtn)openBtn.textContent='Arşiv işlemlerine git →';
  if(livePill){
   livePill.hidden=false;
   livePill.classList.add('is-indeterminate');
   livePill.classList.remove('is-paused');
   if(liveFill)liveFill.style.width='100%';
   if(liveLbl)liveLbl.textContent='Kuyruk';
   if(livePct)livePct.textContent=`${number(pend)}`;
   if(liveMeta){liveMeta.hidden=true;liveMeta.textContent='';}
   livePill.title=`Arşiv dosya kuyruğu işleniyor (${number(pend)} dosya)`;
  }
  return;
 }
 if(jobsActive){
  liveBannerState.targetView='jobs';
  const curJob=jobsData.live_status?.current_job||null;
  if(titleEl)titleEl.textContent=jobsData.stop_requested?'Derin analiz durduruluyor…':'Derin analiz çalışıyor';
  if(badgeEl){badgeEl.textContent=jobsData.stop_requested?'DURDURULUYOR':'CANLI';badgeEl.className='tag '+(jobsData.stop_requested?'is-paused':'is-active');}
  const pct=Math.max(0,Math.min(100,Number(jobsData.progress_percent||0)));
  const etaShort=jobsData.estimated_remaining_seconds!=null?formatDurationTr(jobsData.estimated_remaining_seconds):'';
  const etaTxt=etaShort?`Kalan: ${etaShort}`:'';
  const jobDetail=[curJob?`Belge: ${curJob.file_name}`:(jobsData.live_status?.phase_label||'Analiz sürüyor'),etaTxt].filter(Boolean).join(' · ');
  if(detailEl)detailEl.textContent=jobDetail;
  if(bar)bar.value=pct;
  if(fileLbl)fileLbl.textContent=`${number(jobsData.completed_count||0)} / ${number(jobsData.total_jobs||0)} görev tamamlandı`;
  if(pctEl)pctEl.textContent=`%${pct}`;
  if(subWrap)subWrap.hidden=true;
  if(openBtn)openBtn.textContent='Derin analize git →';
  if(livePill){
   livePill.hidden=false;
   livePill.classList.remove('is-indeterminate','is-paused');
   if(liveFill)liveFill.style.width=`${pct}%`;
   if(liveLbl)liveLbl.textContent=jobsData.stop_requested?'Durduruluyor':'Derin analiz';
   if(livePct)livePct.textContent=`%${pct}`;
   if(liveMeta){liveMeta.textContent=etaShort;liveMeta.hidden=!etaShort;}
   livePill.title=`Derin analiz %${pct} (${number(jobsData.completed_count||0)}/${number(jobsData.total_jobs||0)})`+(jobDetail?` · ${jobDetail}`:'');
  }
  return;
 }
 liveBannerState.targetView='archive-ops';
 if(livePill){
  const pct=pausedRun&&pausedRun.discovery_complete?Math.max(0,Math.min(100,Number(pausedRun.completion_percent||0))):0;
  livePill.hidden=false;
  livePill.classList.remove('is-indeterminate');
  livePill.classList.add('is-paused');
  if(liveFill)liveFill.style.width=`${pct}%`;
  if(liveLbl)liveLbl.textContent='Duraklatıldı';
  if(livePct)livePct.textContent=pausedRun&&pausedRun.discovery_complete?`%${pct}`:'Durak.';
  if(liveMeta){liveMeta.hidden=true;liveMeta.textContent='';}
  livePill.title='Arşiv işlemi duraklatıldı · Devam ettirmek veya kaynak aramak için tıklayın';
 }
}

const jobsState={timerId:null,inFlight:false,queuedRefresh:false,docFilter:'all',docLimit:120,wasRunning:false,lastErrorCount:0};
const jobStagePillLabels={completed:'Tamamlandı',active:'Etkin',paused:'Duraklatıldı',blocked:'Engellendi',pending:'Bekliyor'};
const jobDocStatusMeta={
 running:{label:'İşleniyor',cls:'badge is-active'},
 in_progress:{label:'Sürüyor',cls:'badge is-active'},
 completed:{label:'Tamamlandı',cls:'badge ok'},
 failed:{label:'Hatalı',cls:'badge warn'},
 pending:{label:'Sırada',cls:'badge'}
};
const jobDocStageLabels={
 queued:'Bölüm analizi için sırada',
 section_profile:'Bölüm anlam kartları işleniyor',
 document_profile:'Belge anlam kartı sentezleniyor',
 completed:'Tüm kartlar tamamlandı',
 failed:'Hata incelemesi bekliyor'
};
function formatJobSpeed(speedVal){
 if(speedVal==null||Number.isNaN(Number(speedVal)))return null;
 const n=Number(speedVal);
 return n<0.1?n.toLocaleString('tr-TR',{minimumFractionDigits:4,maximumFractionDigits:4}):n.toLocaleString('tr-TR',{maximumFractionDigits:2});
}
function scheduleJobsPoll(delayMs){
 if(jobsState.timerId){clearTimeout(jobsState.timerId);jobsState.timerId=null;}
 if(document.hidden||liveStreamState.connected||!canAccessArchive()||document.body.dataset.screen!=='jobs')return;
 jobsState.timerId=setTimeout(()=>{
  if(!document.hidden&&!liveStreamState.connected&&canAccessArchive()){
   const screen=document.body.dataset.screen;
   if(screen==='jobs'){
    refreshJobs().catch(()=>{});
   }else{
    scheduleJobsPoll(6000);
   }
  }
 },delayMs);
}
function renderJobsOverview(data){
 liveBannerState.jobsData=data;
 renderLiveActivityBanner();
 syncJobsModelUI(data,true);
 const isRunning=Boolean(data.is_running);
 const stopRequested=Boolean(data.stop_requested);
 const live=data.live_status||{};
 const phase=String(live.phase||'idle');
 const curJob=live.current_job||null;
 const docSum=data.document_summary||{};
 const cov=data.coverage||{};

 const completedStatEl=$('completed-stat');
 if(completedStatEl)completedStatEl.textContent=number(data.completed_count);
 const workerStatusEl=$('worker-status');
 if(workerStatusEl)workerStatusEl.textContent=(stopRequested?'Durduruluyor':(isRunning?'Çalışıyor':'Beklemede'))+(data.deep_model_label?` · ${data.deep_model_label}`:'');
 const jobsRefreshMetaEl=$('jobs-refresh-meta');
 if(jobsRefreshMetaEl)jobsRefreshMetaEl.textContent='Son ölçüm: '+new Date().toLocaleTimeString('tr-TR',{hour:'2-digit',minute:'2-digit',second:'2-digit'});

 const stateEl=$('job-state');
 if(stateEl){
  if(stopRequested){stateEl.textContent='DURDURULUYOR';stateEl.className='tag is-paused';}
  else if(isRunning&&phase==='preparing'){stateEl.textContent='HAZIRLANIYOR';stateEl.className='tag is-active';}
  else if(isRunning){stateEl.textContent='ÇALIŞIYOR';stateEl.className='tag is-active';}
  else if(data.last_error){stateEl.textContent='ENGELLENDİ';stateEl.className='tag warn';}
  else if(data.last_stop_message){stateEl.textContent='DURDURULDU';stateEl.className='tag is-paused';}
  else if(data.analysis_complete){stateEl.textContent='TAMAMLANDI';stateEl.className='tag ok';}
  else{stateEl.textContent='BEKLEMEDE';stateEl.className='tag';}
 }

 const stopBtn=document.querySelector('[data-job="stop"]');
 const enqBtn=document.querySelector('[data-job="enqueue"]');
 const retryBtn=document.querySelector('[data-job="retry"]');
 if(stopBtn){stopBtn.disabled=!isRunning||stopRequested;stopBtn.textContent=stopRequested?'Durduruluyor…':'Güvenli durdur';}
 if(enqBtn)enqBtn.disabled=isRunning;
 if(retryBtn)retryBtn.disabled=isRunning||Number(data.failed_count||0)===0;

 const jobProgressEl=$('job-progress');
 if(jobProgressEl)jobProgressEl.value=Number(data.progress_percent||0);
 const speedFormatted=formatJobSpeed(data.last_speed_jobs_per_sec);
 const speedTxt=speedFormatted!=null?`${speedFormatted} görev/sn${data.speed_is_live?' (canlı)':''}`:(isRunning?'Ölçülüyor':'Henüz ölçülmedi');
 const etaTxt=data.estimated_remaining_seconds==null?(isRunning?'Yeterli örnek bekleniyor':'Henüz ölçülmedi'):formatDurationTr(data.estimated_remaining_seconds);
 const jobProgLabelEl=$('job-progress-label');
 if(jobProgLabelEl){
  jobProgLabelEl.textContent=isRunning?(curJob?`İşleniyor: ${curJob.file_name}`:(live.phase_label||'Analiz hazırlanıyor')):`Genel kuyruk ilerlemesi (${number(data.completed_count)} / ${number(data.total_jobs)} görev)`;
 }
 const jobProgMetaEl=$('job-progress-meta');
 if(jobProgMetaEl)jobProgMetaEl.textContent=`%${number(data.progress_percent||0)} · Hız: ${speedTxt} · Kalan: ${etaTxt}`;

 const secTotal=Number(cov.total_sections||0);
 const secDone=Number(cov.llm_processed_sections||0)+Number(cov.empty_verified_sections||0);
 const statsHost=$('job-stats');
 if(statsHost){
  statsHost.replaceChildren();
  const runningVal=Math.max(Number(data.running_count||0),curJob?1:0);
  const compDocs=`${number(docSum.completed_docs||0)}/${number(docSum.total_docs||0)}`;
  const compSecs=`${number(secDone)}/${number(secTotal)}`;
  for(const [label,value] of [
   ['Bekleyen',data.pending_count],
   ['İşleniyor',runningVal],
   ['Tamamlanan Bölüm',compSecs],
   ['Tamamlanan Belge',compDocs],
   ['Hatalı',data.failed_count],
   ['Kısmi',Number(cov.partial_sections||0)]
  ]){
   const box=document.createElement('div');box.className='job-stat';box.textContent=label;
   const n=document.createElement('strong');n.textContent=typeof value==='number'?number(value):String(value);
   box.append(n);statsHost.append(box);
  }
 }

 const covHost=$('jobs-coverage-summary');
 if(covHost){
  covHost.replaceChildren();
  const chips=[
   {lbl:`Model üretimi: ${number(cov.llm_processed_sections||0)}`,cls:'badge ok'},
   {lbl:`Doğrulanmış boş: ${number(cov.empty_verified_sections||0)}`,cls:'badge'},
   {lbl:`OCR bekleyen: ${number(cov.ocr_pending_documents||0)}`,cls:Number(cov.ocr_pending_documents||0)>0?'badge warn':'badge'},
   {lbl:`Okunamayan dosya: ${number(cov.unreadable_or_failed_documents||0)}`,cls:Number(cov.unreadable_or_failed_documents||0)>0?'badge warn':'badge'},
   {lbl:`Kanıtlı olgu: ${number(cov.grounded_facts_accepted||0)}`,cls:'badge'}
  ];
  chips.forEach(c=>{const sp=document.createElement('span');sp.className=c.cls;sp.textContent=c.lbl;covHost.append(sp);});
  const methods=Array.isArray(data.production_method_details)?data.production_method_details:[];
  methods.forEach(m=>{
   const sp=document.createElement('span');
   sp.className='badge'+(m.method==='legacy_unknown'?' warn':'');
   sp.textContent=`${m.label}: ${number(m.count)}`;
   covHost.append(sp);
  });
 }

 const banner=$('job-status-banner');
 if(banner){
  banner.replaceChildren();
  if(data.last_error){
   banner.hidden=false;banner.className='warning-banner jobs-status-banner is-failed';
   const st=document.createElement('strong');st.textContent='Analiz Duraklatıldı / Engellendi';
   const tx=document.createTextNode(String(data.last_error));
   banner.append(st,tx);
  }else if(stopRequested){
   banner.hidden=false;banner.className='warning-banner jobs-status-banner is-paused';
   const st=document.createElement('strong');st.textContent='Güvenli Durdurma İstendi';
   const tx=document.createTextNode('Etkin model çağrısı kesiliyor; tamamlanan parçalar diske kaydedilip korunacak.');
   banner.append(st,tx);
  }else if(data.last_stop_message){
   banner.hidden=false;banner.className='warning-banner jobs-status-banner is-paused';
   const st=document.createElement('strong');st.textContent='Güvenli Şekilde Durduruldu';
   const tx=document.createTextNode(String(data.last_stop_message));
   banner.append(st,tx);
  }else if(data.analysis_complete){
   banner.hidden=false;banner.className='warning-banner jobs-status-banner is-ok';
   const st=document.createElement('strong');st.textContent='Yerel Anlamlandırma Tamamlandı';
   const tx=document.createTextNode('Tüm etkin belgeler ve bölümler seçili modelle doğrulandı.');
   banner.append(st,tx);
  }else{
   banner.hidden=true;
  }
 }

 const jobResultEl=$('job-result');
 if(jobResultEl){
  jobResultEl.textContent=data.last_error?data.last_error:
   (data.last_stop_message?'Analiz durduruldu.':(data.analysis_complete?'Analiz tamamlandı.':''));

 }

 const jobsElapsedBadge=$('jobs-elapsed-badge');
 if(jobsElapsedBadge){
  const elSec=Number(live.elapsed_sec||0);
  jobsElapsedBadge.textContent=(isRunning||elSec>0)?`Süre: ${formatDurationTr(elSec)}`:'Süre: —';
  jobsElapsedBadge.className='tag'+(stopRequested?' is-paused':(isRunning?' is-active':''));
 }
 const jobsPhaseSummary=$('jobs-phase-summary');
 if(jobsPhaseSummary)jobsPhaseSummary.textContent=live.detail||data.eta_note||'Belgeler sırayla işlenir; her belgenin bölümleri bitince belge anlam kartı oluşturulur.';

 const stagesHost=$('jobs-stages');
 if(stagesHost){
  stagesHost.replaceChildren();
  const stages=Array.isArray(data.stages)?data.stages:[];
  stages.forEach(s=>{
   const card=document.createElement('div');
   const st=String(s.status||'pending');
   card.className=`jobs-step is-${st}`;
   const head=document.createElement('div');head.className='jobs-step-head';
   const num=document.createElement('span');num.className='jobs-step-num';num.textContent=st==='completed'?'✓':String(s.order||'•');
   const pill=document.createElement('span');pill.className='jobs-step-pill';pill.textContent=jobStagePillLabels[st]||st;
   head.append(num,pill);
   const title=document.createElement('div');title.className='jobs-step-title';title.textContent=s.title||'';
   const detail=document.createElement('div');detail.className='jobs-step-detail';detail.textContent=s.detail||'';
   card.append(head,title,detail);
   stagesHost.append(card);
  });
 }

 const liveBox=$('jobs-live-box'),liveTitle=$('jobs-live-title'),liveBadge=$('jobs-live-badge'),liveSub=$('jobs-live-subtitle');
 const segWrap=$('jobs-seg-progress-wrap'),segLbl=$('jobs-seg-progress-label'),segPct=$('jobs-seg-progress-pct'),segBar=$('jobs-seg-progress');
 if(liveBox&&liveTitle&&liveBadge&&liveSub){
  liveBox.className='jobs-live-box'+(stopRequested||data.last_stop_message&&!isRunning?' is-paused':(isRunning?' is-running':(data.last_error?' is-blocked':'')));
  liveTitle.replaceChildren();
  if(curJob){
   if(curJob.doc_id){
    const btn=document.createElement('button');btn.type='button';btn.className='jobs-live-title-btn';
    btn.textContent=curJob.file_name||`Belge #${curJob.doc_id}`;
    btn.addEventListener('click',()=>openSource(curJob.doc_id));
    liveTitle.append(btn);
   }else{
    liveTitle.textContent=curJob.file_name||'İşleniyor';
   }
   const jtLbl=curJob.job_type==='document_profile'?'Belge Anlam Kartı':'Bölüm Analizi';
   liveBadge.textContent=`${jtLbl} · ${formatDurationTr(curJob.elapsed_sec||0)}`;
   liveBadge.className='tag '+(stopRequested?'is-paused':'is-active');
   const segTotal=Number(curJob.segment_total||0),segIdx=Number(curJob.segment_index||0);
   const secTxt=curJob.section_title||(curJob.job_type==='document_profile'?'Belge özeti sentezleniyor':'Bölüm içeriği çözümleniyor');
   const sPhase=String(curJob.stream_phase||'');
   const tChars=Number(curJob.thinking_chars||0),rChars=Number(curJob.response_chars||0);
   let streamSuffix='';
   if(sPhase==='generating')streamSuffix=` · JSON üretiliyor (${number(rChars)} krk)`;
   else if(sPhase==='thinking')streamSuffix=` · Düşünme sürüyor (${number(tChars)} krk)`;
   else if(sPhase==='waiting_first_token')streamSuffix=' · Model metni okuyor / ilk token bekleniyor';
   else if(sPhase==='connecting')streamSuffix=' · Model çağrısı başlatılıyor';
   const hbAge=curJob.heartbeat_age_sec!=null?` · Son etkinlik: ${Math.max(0,Math.round(Number(curJob.heartbeat_age_sec)))} sn önce`:'';
   liveSub.textContent=(segTotal>1?`${secTxt} · Parça ${segIdx||1}/${segTotal}`:secTxt)+streamSuffix+hbAge;
   if(segWrap){
    if(segTotal>0){
     segWrap.hidden=false;
     const sPct=Math.min(100,Math.round(((segIdx||1)/segTotal)*100));
     if(segLbl)segLbl.textContent=segTotal>1?`Bölüm parçası ${segIdx||1}/${segTotal}`:'Tek parça model çağrısı';
     if(segPct)segPct.textContent=`${segIdx||1}/${segTotal} (%${sPct})`;
     if(segBar)segBar.value=sPct;
    }else{
     segWrap.hidden=true;
    }
   }
  }else if(isRunning){
   liveTitle.textContent=live.phase_label||'Hazırlanıyor';
   liveBadge.textContent=stopRequested?'Durduruluyor':'Etkin';
   liveBadge.className='tag '+(stopRequested?'is-paused':'is-active');
   liveSub.textContent=live.detail||'Kuyruktaki sıradaki görev alınıyor…';
   if(segWrap)segWrap.hidden=true;
  }else if(data.last_stop_message){
   liveTitle.textContent='Güvenli şekilde durduruldu';
   liveBadge.textContent='Durduruldu';
   liveBadge.className='tag is-paused';
   liveSub.textContent=`${data.last_stop_message} Tekrar başlattığınızda tamamlanan parçalar atlanarak sıradaki belgeden devam edilir.`;
   if(segWrap)segWrap.hidden=true;
  }else if(data.last_error){
   liveTitle.textContent='İşlem duraklatıldı';
   liveBadge.textContent='Engellendi';
   liveBadge.className='tag warn';
   liveSub.textContent=String(data.last_error);
   if(segWrap)segWrap.hidden=true;
  }else if(data.analysis_complete){
   liveTitle.textContent='Tüm belgeler analiz edildi';
   liveBadge.textContent='Tamamlandı';
   liveBadge.className='tag ok';
   liveSub.textContent='Kuyrukta bekleyen bölüm veya belge kalmadı.';
   if(segWrap)segWrap.hidden=true;
  }else{
   liveTitle.textContent='Etkin görev yok';
   liveBadge.textContent='Beklemede';
   liveBadge.className='tag';
   liveSub.textContent=Number(data.pending_count||0)>0?`${number(data.pending_count)} bekleyen görev belge sırasıyla işlenmeye hazır.`:'Kuyrukta bekleyen görev yok.';
   if(segWrap)segWrap.hidden=true;
  }
 }

 const evList=$('jobs-events-list'),evCnt=$('jobs-events-count');
 const events=Array.isArray(live.recent_events)?live.recent_events:[];
 if(evCnt)evCnt.textContent=String(events.length);
 if(evList){
  evList.replaceChildren();
  if(!events.length){
   const p=document.createElement('p');p.className='muted small';
   p.textContent=isRunning?'İlk adım tamamlandığında burada listelenecek…':'Henüz bu oturumda kaydedilmiş adım yok.';
   evList.append(p);
  }else{
   events.forEach(ev=>{
    const row=document.createElement('div');row.className='jobs-event-row';
    const main=document.createElement('div');main.className='jobs-event-main';
    const title=document.createElement('strong');title.textContent=ev.file_name||`Belge #${ev.doc_id}`;
    const sec=ev.section_title?` · ${ev.section_title}`:'';
    const msg=ev.message?` — ${ev.message}`:'';
    main.append(title,document.createTextNode(sec+msg));
    const meta=document.createElement('div');meta.className='jobs-event-meta';
    if(ev.duration_sec!=null){
     const dur=document.createElement('span');dur.textContent=`${ev.duration_sec} sn`;meta.append(dur);
    }
    const t=formatShortTime(ev.timestamp);
    if(t){const ts=document.createElement('span');ts.textContent=t;meta.append(ts);}
    const stB=document.createElement('span');
    const stKey=String(ev.status||'completed');
    stB.className='badge '+(stKey==='completed'?'ok':(stKey==='failed'||stKey==='blocked'||stKey==='paused'?'warn':''));
    stB.textContent=stKey==='completed'?'Tamam':(stKey==='paused'?'Durduruldu':(stKey==='blocked'?'Engellendi':'Hatalı'));
    meta.append(stB);
    row.append(main,meta);
    evList.append(row);
   });
  }
 }

 const docSumLine=$('jobs-doc-summary-line');
 if(docSumLine){
  docSumLine.textContent=`Toplam ${number(docSum.total_docs||0)} belge · Tamamlanan: ${number(docSum.completed_docs||0)} · Sürüyor: ${number(docSum.in_progress_docs||0)} · Sırada: ${number(docSum.pending_docs||0)} · Hatalı: ${number(docSum.failed_docs||0)}`;
 }
 const qBody=$('jobs-doc-queue-body');
 if(qBody){
  qBody.replaceChildren();
  const docs=Array.isArray(data.document_queue)?data.document_queue:[];
  if(!docs.length){
   const tr=document.createElement('tr');const td=cell('Bu filtreye uyan belge bulunamadı.');td.colSpan=5;tr.append(td);qBody.append(tr);
  }else{
   docs.forEach(doc=>{
    const tr=document.createElement('tr');
    const ordTd=cell(`#${doc.order_index}`);

    const docTd=cell('');
    const btn=document.createElement('button');btn.type='button';btn.className='text-button';
    btn.textContent=doc.file_name||`Belge #${doc.doc_id}`;
    btn.addEventListener('click',()=>openSource(doc.doc_id));
    const sub=document.createElement('small');sub.className='muted';
    sub.textContent=`#${doc.doc_id} · ${String(doc.category||'').toUpperCase()} · ${number(doc.total_jobs)} görev`;
    docTd.append(btn,document.createElement('br'),sub);

    const stgTd=cell(doc.active_section_title||jobDocStageLabels[doc.current_stage]||doc.current_stage||'—');
    if(doc.last_error){
     const errSmall=document.createElement('small');errSmall.className='muted';errSmall.textContent=doc.last_error;
     stgTd.append(document.createElement('br'),errSmall);
    }

    const progTd=cell('');
    const pWrap=document.createElement('div');pWrap.className='jobs-doc-progress';
    const pBar=document.createElement('progress');pBar.max=100;pBar.value=Number(doc.progress_percent||0);
    const pMeta=document.createElement('div');pMeta.className='jobs-doc-progress-meta';
    const secTxt=document.createElement('span');
    const dpDone=doc.doc_profile_status==='completed'?'Kart: Tamam':(doc.doc_profile_status==='running'?'Kart: İşleniyor':'Kart: Bekliyor');
    secTxt.textContent=`${number(doc.completed_sections)}/${number(doc.total_sections)} bölüm · ${dpDone}`;
    const pctTxt=document.createElement('strong');pctTxt.textContent=`%${number(doc.progress_percent||0)}`;
    pMeta.append(secTxt,pctTxt);
    pWrap.append(pBar,pMeta);
    progTd.append(pWrap);

    const stTd=cell('');
    const badgeMeta=jobDocStatusMeta[doc.doc_status]||{label:doc.doc_status||'—',cls:'badge'};
    const bEl=document.createElement('span');bEl.className=badgeMeta.cls;bEl.textContent=badgeMeta.label;
    stTd.append(bEl);

    tr.append(ordTd,docTd,stgTd,progTd,stTd);
    qBody.append(tr);
   });
  }
 }
}
async function refreshJobs(signal){
 if(jobsState.inFlight){
  jobsState.queuedRefresh=true;
  return null;
 }
 jobsState.inFlight=true;
 try{
  const params=new URLSearchParams({doc_limit:String(jobsState.docLimit)});
  if(jobsState.docFilter&&jobsState.docFilter!=='all')params.set('doc_filter',jobsState.docFilter);
  const data=await api('/api/jobs/overview?'+params.toString(),undefined,undefined,{signal});
  renderJobsOverview(data);
  jobsState.lastErrorCount=0;
  jobsState.wasRunning=Boolean(data.is_running||data.stop_requested);
  scheduleJobsPoll(jobsState.wasRunning?1200:6000);
  return data;
 }catch(err){
  jobsState.lastErrorCount+=1;
  const jobResultEl=$('job-result');
  if(jobResultEl&&!jobResultEl.textContent) jobResultEl.textContent='Kuyruk durumu alınamadı: '+err.message;
  scheduleJobsPoll(Math.min(15000,3000*Math.max(1,jobsState.lastErrorCount)));
  throw err;
 }finally{
  jobsState.inFlight=false;
  if(jobsState.queuedRefresh){
   jobsState.queuedRefresh=false;
   if(!document.hidden){
    setTimeout(()=>{refreshJobs().catch(()=>{});},0);
   }
  }
 }
}
function updateColumnHints(){
 const tables=state.analyticsTables||[];
 const sheet=$('analysis-sheet').value.trim();
 const scoped=sheet?tables.filter(t=>t.sheet_name===sheet):tables;
 const active=scoped.length?scoped:tables;
 const cols=[];
 active.forEach(t=>(t.headers||[]).forEach(h=>{if(!cols.includes(h))cols.push(h);}));
 const colList=$('column-list');
 colList.replaceChildren();
 cols.forEach(h=>{const opt=document.createElement('option');opt.value=h;colList.append(opt);});
 const named=cols.filter(h=>!/^[A-Z]{1,2}$/.test(h));
 const preview=(named.length?named:cols);
 const sheets=tables.map(t=>t.sheet_name);
 $('analysis-hint').textContent=tables.length?`Sayfalar (${tables.length}): ${sheets.join(', ')} · Sütunlar: ${preview.slice(0,12).join(', ')}${preview.length>12?' …':''}`:'Bu belgede yapısal Excel hücresi bulunamadı.';
}
async function loadAnalyticsTables(docId,signal){
 state.analyticsTables=[];
 const sheetList=$('sheet-list'),columnList=$('column-list'),hintEl=$('analysis-hint');
 sheetList.replaceChildren();columnList.replaceChildren();
 if(!docId){hintEl.textContent='Excel belgesi seçildiğinde sayfa ve sütun önerileri burada görüntülenir.';return;}
 try{
  const tables=await api(`/api/analytics/tables/${docId}`,undefined,undefined,{signal});
  state.analyticsTables=tables;
  tables.forEach(t=>{const opt=document.createElement('option');opt.value=t.sheet_name;sheetList.append(opt);});
  const sheetInput=$('analysis-sheet');
  if(tables.length===1&&!sheetInput.value){sheetInput.value=tables[0].sheet_name;}
  updateColumnHints();
 }catch(error){
  hintEl.textContent='Tablo şeması alınamadı.';
  if(signal)throw error;
 }
}
function syncScanComputeSelects(compute){
 if(!compute||typeof compute!=='object')return;
 const ocrSel=$('scan-ocr-device'),embSel=$('scan-embedding-device'),pdfSel=$('scan-pdf-backend');
 if(ocrSel&&compute.ocr_device)ocrSel.value=compute.ocr_device;
 if(embSel&&compute.embedding_device)embSel.value=compute.embedding_device;
 if(pdfSel&&compute.pdf_backend)pdfSel.value=compute.pdf_backend;
}
async function refreshSystemDetails(signal){
 const status=await api('/api/status',undefined,undefined,{signal});
 document.querySelectorAll('[data-stat]').forEach(el=>el.textContent=number(status.catalog[el.dataset.stat]));
 $('ollama-status').textContent=status.embedding_ready?`Hazır (${status.embedding_model||'EmbeddingGemma'})`:'Hazır değil';
 syncLocalModelUI(status);
 syncScanComputeSelects(status.compute);
 const cp=status.cloud_provider||{};
 const backendNames={gemini_rest_api:'Doğrudan API',none:'Hazır değil'};
 const apiDefault=state.apiModels.find(m=>m.choice===state.defaultApiModel);
 const cpLabel=apiDefault?.label||backendNames[cp.active_backend]||cp.active_backend||'Bilinmiyor';
 const cloudReady=apiDefault?.ready??cp.ready;
 const fullUnrestricted=Boolean(status.allow_cloud_for_confidential&&status.allow_cloud_for_internal);
 const permScope=fullUnrestricted?'Tam yetkili (Gizlilik kısıtı yok)':(status.allow_cloud_for_confidential?'Tam izinli (Kurum içi + Gizli)':'Kurum içi izinli');
 $('cloud-policy-detail').textContent=fullUnrestricted?'Kurum içi belgeler, gizli belgeler ve kişisel veriler seçilen bulut modeliyle işlenebilir.':status.allow_cloud_for_internal?'Kurum içi içerik için bulut aktarımı açık. Gizli belgeler ve tespit edilen kişisel veriler için paylaşılan model gerekir.':'Kurum içi ve gizli içerik için bulut aktarımı kapalı. Açık belgeler, seçtiğiniz yönteme göre bulutta işlenebilir.';
 $('cloud-status').textContent=status.allow_cloud_for_internal?(cloudReady?`${cpLabel} · ${permScope}`:`${permScope} · Sağlayıcı yok`):(cp.ready?`Kapalı (${cpLabel} hazır)`:'Kapalı (yalnız yerel)');
 const searchBackendEl=$('search-backend');
 if(searchBackendEl)searchBackendEl.textContent=status.vector_backend||'Yerel Arama Dizini';
 const vv=status.vector_verification||null;
 const isWarmingUp=Boolean(status.vector_store&&status.vector_store.warming_up);
 const vectorNoteEl=$('vector-note');
 if(vectorNoteEl)vectorNoteEl.textContent=isWarmingUp?'Qdrant vektör indeksi arka planda hazırlanıyor; kısa süre içinde otomatik etkinleşecek.':((vv&&vv.status_code==='activation_pending')?`${vv.status_label||'Etkinleştirme bekleniyor'} · ${status.embedding_model||'vektör'} sürümü arka planda otomatik yeniden denenecek.`:((status.vector_store&&status.vector_store.enabled)?`Qdrant (${status.vector_store.mode}) aktif · Vektörleştirme: ${status.embedding_model||'bilinmiyor'} (${status.embedding_ready?'hazır':'yedek özet'})`:'Vektör deposu devre dışı; yerel arama dizini kullanılıyor.'));
 const qdrantPilotEl=$('qdrant-pilot-status');
 if(qdrantPilotEl)qdrantPilotEl.textContent=isWarmingUp?'Vektör indeksi hazırlanıyor...':((vv&&vv.status_code==='activation_pending')?(vv.status_label||'Etkinleştirme bekleniyor'):((status.vector_store&&status.vector_store.enabled)?`Qdrant (${status.vector_store.mode}) + ${status.embedding_model||'vektörleştirme'} aktif`:'Vektör deposu bekleniyor'));
 const relCountEl=$('relations-count');
 if(relCountEl)relCountEl.textContent=number(status.catalog.total_relations);
 const allowedRootsEl=$('allowed-roots');
 allowedRootsEl.replaceChildren();
 for(const path of status.allowed_roots){
  const li=document.createElement('li');
  li.textContent=path;
  allowedRootsEl.append(li);
 }
 const unrestrictedPaths=Boolean(status.allow_unrestricted_paths);
 const rootsNoteEl=$('allowed-roots-note');
 if(rootsNoteEl)rootsNoteEl.textContent=unrestrictedPaths?'Tam erişim etkin: Seçtiğiniz tüm yerel ve ağ klasörleri taranabilir; taranan klasörler otomatik izleme listesine eklenir.':'Arşiv taraması bu klasörlerle sınırlıdır.';
 const scanNoteEl=$('scan-path-note');
 if(scanNoteEl)scanNoteEl.textContent=unrestrictedPaths?'Seçtiğiniz tüm yerel klasörler ve ağ yolları taranabilir. Tarama arka planda sürer; ilerlemeyi bu ekrandan veya Arşiv işlemleri sekmesinden canlı izleyebilirsiniz.':'Yalnızca yapılandırmada izin verilen kökler taranabilir. Tarama arka planda sürer ve Arşiv işlemleri ekranından canlı izlenir.';
 if(isWarmingUp&&!state.warmupRefreshTimer){
  state.warmupRefreshTimer=setTimeout(()=>{
   state.warmupRefreshTimer=null;
   if(['overview','quality'].includes(document.body.dataset.screen)&&!document.hidden){
    refreshSystemDetails().catch(()=>{});
   }
  },5000);
 }
 return status;
}
let documentsRequest=null;
async function refreshDocuments(signal){
 if(!canAccessArchive())return;
 if(documentsRequest&&!documentsRequest.signal?.aborted) return documentsRequest.promise;
 const request={signal};
 documentsRequest=request;
 request.promise=(async()=>{
  const docs=await api('/api/archive/documents',undefined,undefined,{signal});
  state.documents=docs;
  const analysisDocEl=$('analysis-doc');
  const selected=analysisDocEl.value;
  analysisDocEl.replaceChildren(new Option('Belge seçin',''));
  docs.filter(d=>d.category==='excel').forEach(d=>analysisDocEl.append(new Option(`${d.file_name} (#${d.id})`,String(d.id))));
  analysisDocEl.value=selected;
  renderDocuments();
  if(document.body.dataset.screen==='analytics'&&analysisDocEl.value){
   await loadAnalyticsTables(analysisDocEl.value,signal);
  }
 })();
 try{return await request.promise;}
 finally{if(documentsRequest===request)documentsRequest=null;}
}
async function refresh(){
 if(state.busy)return;
 state.busy=true;
 const button=$('refresh');
 button.disabled=true;
 try{
  const view=document.body.dataset.screen;
  if(view==='research')await refreshWorkspaceModels();
  else await loadViewData(view);
  $('updated-at').textContent='Son güncelleme '+new Date().toLocaleTimeString('tr-TR',{hour:'2-digit',minute:'2-digit'});
 }catch(error){
  notice(error.message,true);
 }finally{
  state.busy=false;
  button.disabled=false;
 }
}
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
  let pendingError=null;
  try{
   const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:internalController.signal});
   if(!response.ok){let msg='Akış başlatılamadı.';try{const d=await response.json();msg=d.detail||d.error||msg;}catch{}pendingError=new Error(msg);return;}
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
    pendingError=cErr;
    return;
   }
   if(abortReason==='first_event_timeout'){
    pendingError=new Error('Sunucudan akış yanıtı zamanında başlamadı. Lütfen tekrar deneyin veya yeni sohbet açın.');
    return;
   }
   if(abortReason==='idle_timeout'){
    pendingError=new Error('Sunucudan uzun süre yeni veri alınamadı (akış zaman aşımı).');
    return;
   }
   pendingError=err;
  }finally{
   if(timerId)clearTimeout(timerId);
   if(signal)signal.removeEventListener('abort',forwardAbort);
   if(reader){try{await reader.cancel();}catch{}}
  }
  if(pendingError)throw pendingError;
 }
 function buildPdfBanner(fileObj){
  const line=document.createElement('p');line.className='pdf-banner';
  const fname=fileObj.file_name||'dosya';
  const link=document.createElement('a');link.className='inline-export-link';link.href=fileObj.download_url;link.download=fname;link.textContent=fname;
  const description=fileObj.desktop_path?` masaüstüne kaydedildi (${fileObj.desktop_path}).`:' hazır.';
  line.append(link,description);
  return line;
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
  const showReloadError=errMsg=>{
   errBox.textContent=errMsg;
   errBox.hidden=false;
   reloadBtn.disabled=false;
   reloadBtn.textContent='Seçenekleri yeniden yükle';
  };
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
    if(!validCards.length){showReloadError('Sunucuda bekleyen seçim kartı bulunamadı.');return;}
    const holder=document.createElement('div');holder.className='question-cards-holder';
    validCards.forEach(c=>holder.append(buildQuestionCard(c)));
    sec.replaceWith(holder);
   }catch(err){
    showReloadError((err&&err.message)?err.message:'Seçenekler yeniden yüklenemedi.');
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
   card.card_type==='person_field_conflict_question'||
   card.field_id==='tc_source_conflict'||
   String(card.field_id||'').startsWith('pft_row_')||
   opts.some(o=>o&&(o.kind==='source'||String(o.option_id||'').startsWith('tc_src:')||String(o.option_id||'').startsWith('pft_src:')));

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
  const showSubmitError=msg=>{
   errBox.textContent=msg;
   errBox.hidden=false;
   submitting=false;
   setDisabled(false);
  };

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
    try{data=await response.json();}catch{showSubmitError('Sunucudan geçerli bir yanıt alınamadı.');return;}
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
     showSubmitError((data&&(data.detail||data.error))||'Yanıt kaydedilemedi.');
     return;
    }
    if(data.answered_card){
     const lockedCard=buildQuestionCard(data.answered_card);
     sec.replaceWith(lockedCard);
    }
    if(!data.idempotent_replay){
     if(data.next_card){
      const nextMsg=data.next_message||{};
      const isGeneralPdf=(data.next_card.card_type==='general_pdf_question')||(nextMsg.provider_used==='general_pdf_workflow');
      const isPersonTable=(data.next_card.card_type==='person_field_conflict_question')||(nextMsg.provider_used==='person_field_table_workflow');
      const wfProvider=nextMsg.provider_used||(isPersonTable?'person_field_table_workflow':(isGeneralPdf?'general_pdf_workflow':'official_document_workflow'));
      const defaultMeta=isPersonTable?'Kaynaklı Alan Tablosu · Seçim Bekleniyor':(isGeneralPdf?'Belge Hazırlama Asistanı · Tercih Bekleniyor':'Resmî Belge Asistanı · Ek Bilgi Bekleniyor');
      appendOfficialDocFollowupTurn({
       question:card.prompt||'Belge hazırlama',
       messageId:nextMsg.id,
       answer:nextMsg.content||data.next_card.prompt||'Devam etmek için aşağıdaki bilgiyi tamamlayın.',
       meta:nextMsg.meta||defaultMeta,
       providerUsed:wfProvider,
       sources:Array.isArray(nextMsg.citations)?nextMsg.citations:[],
       notes:[],
       status:'needs_clarification',
       coverage:nextMsg.coverage||{knowledge_type:'general',provider_used:wfProvider,task_id:data.task_id,document_id:card.document_id},
       warnings:Array.isArray(nextMsg.warnings)?nextMsg.warnings:[],
       interactiveCards:[data.next_card],
       createdAt:nextMsg.created_at||new Date().toISOString()
      });
     }else if(data.completed&&data.payload){
      const p=data.payload;
      const wfProvider=p.provider_used||(card.card_type==='person_field_conflict_question'?'person_field_table_workflow':(card.card_type==='general_pdf_question'?'general_pdf_workflow':'official_document_workflow'));
      const doneMeta=(wfProvider==='general_pdf_workflow')
       ?'Belge Hazırlama Asistanı · PDF Hazır'
       :(wfProvider==='person_field_table_workflow'
        ?(p.status==='partial'?'Kaynaklı Alan Tablosu · Kısmi':'Kaynaklı Alan Tablosu · Tamamlandı')
        :(wfProvider==='bulk_research_pipeline'
         ?(p.status==='partial'?'Kanıtlı Toplu Araştırma · Kısmi':'Kanıtlı Toplu Araştırma · Excel Hazır')
         :(wfProvider==='validation_conflict_resolution'?'Çakışma Tercihi Kaydedildi':'Resmî Belge Asistanı · PDF Hazır')));
      appendOfficialDocFollowupTurn({
       question:p.question||'Belge hazırlama',
       messageId:data.final_message?.id||p.message_id,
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
       createdAt:new Date().toISOString()
      });
      const immediateTitle=data.session_title||p.session_title||'';
      const activeChatTitle=$('active-chat-title');
      if(immediateTitle&&activeChatTitle)activeChatTitle.textContent=immediateTitle;
      await loadChatSessions().catch(()=>{});
      const activeMeta=state.chatSessions.find(s=>s.id===state.activeSessionId);
      if(activeMeta)updateChatHeader(activeMeta);
      scheduleAsyncTitleSync(state.activeSessionId);
     }
    }
   }catch(err){
    showSubmitError((err&&err.message)?err.message:'Yanıt gönderilirken hata oluştu.');
   }
  };

 // --- 1. Kaynak Seçimi Kartı (çelişen T.C. kaynakları vb.) ---
 if(isSourceSelectionCard){
  const radioName=`qsrc_${card.question_id}`;
  const sourceOpts=opts.filter(o=>o.kind==='source'||String(o.option_id||'').startsWith('tc_src:')||String(o.option_id||'').startsWith('pft_src:'));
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
   makeAltRow(manualOpt,(manualOpt&&manualOpt.label)||'Numarayı kendim gireceğim',manualBox),
   makeAltRow(blankOpt,(blankOpt&&blankOpt.label)||'PDF’de boş bırak')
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
 const idEl=$('org-profile-id'),legalEl=$('org-legal-name'),addrEl=$('org-address');
 const sigNameEl=$('org-signatory-name'),sigTitleEl=$('org-signatory-title');
 const reqTcEl=$('org-require-tc'),isDefEl=$('org-is-default');
 const saveBtn=$('org-profile-save-btn'),cancelBtn=$('org-profile-cancel-btn');
 if(idEl)idEl.value='';
 if(legalEl)legalEl.value='';
 if(addrEl)addrEl.value='';
 if(sigNameEl)sigNameEl.value='';
 if(sigTitleEl)sigTitleEl.value='';
 if(reqTcEl)reqTcEl.checked=false;
 if(isDefEl)isDefEl.checked=false;
 if(saveBtn)saveBtn.textContent='Profili kaydet';
 if(cancelBtn)cancelBtn.hidden=true;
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
   const idEl=$('org-profile-id'),legalEl=$('org-legal-name'),addrEl=$('org-address');
   const sigNameEl=$('org-signatory-name'),sigTitleEl=$('org-signatory-title');
   const reqTcEl=$('org-require-tc'),isDefEl=$('org-is-default');
   const saveBtn=$('org-profile-save-btn'),cancelBtn=$('org-profile-cancel-btn');
   if(idEl)idEl.value=String(p.id);
   if(legalEl)legalEl.value=p.legal_name||'';
   if(addrEl)addrEl.value=p.address||'';
   if(sigNameEl)sigNameEl.value=p.signatory_name||'';
   if(sigTitleEl)sigTitleEl.value=p.signatory_title||'';
   if(reqTcEl)reqTcEl.checked=Boolean(p.require_tc_kimlik);
   if(isDefEl)isDefEl.checked=Boolean(p.is_default);
   if(saveBtn)saveBtn.textContent='Profili güncelle';
   if(cancelBtn)cancelBtn.hidden=false;
   if(legalEl)legalEl.focus();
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
async function loadOrgProfiles(signal){
 if(!canAccessArchive()){
  state.orgProfiles=[];
  renderOrgProfiles();
  return;
 }
 try{
  const list=await api('/api/org-profiles',undefined,undefined,{signal});
  state.orgProfiles=Array.isArray(list)?list:[];
  renderOrgProfiles();
 }catch(error){
  if(signal)throw error;
 }
}
const welcomeContent = document.querySelector('#answer .empty-state').cloneNode(true);
function createEmptyStateEl(){
 return welcomeContent.cloneNode(true);
}
function createUserTurnEl(text, createdAt, attachments=[]){
 const turn=document.createElement('div');turn.className='chat-turn user';
 const head=document.createElement('div');head.className='chat-turn-head';
 const who=document.createElement('span');who.textContent='Siz';
 const when=document.createElement('span');when.textContent=formatShortTime(createdAt);
 head.append(who,when);
 turn.append(head);
 const atts=Array.isArray(attachments)?attachments.filter(Boolean):[];
 if(atts.length){
  const list=document.createElement('div');list.className='user-attachments-list';
  atts.forEach(att=>{
   const chip=document.createElement('div');chip.className='user-att-chip';
   const ext=document.createElement('span');ext.className='user-att-ext';
   ext.textContent=formatFileExtBadge(att.file_name,att.extension);
   const name=document.createElement('span');name.className='user-att-name';
   name.textContent=att.file_name||'Ek dosya';
   name.title=att.file_name||'Ek dosya';
   chip.append(ext,name);
   if(att.size_bytes!=null&&Number(att.size_bytes)>0){
    const sz=document.createElement('small');sz.className='user-att-size';
    sz.textContent=formatFileSizeTr(att.size_bytes);
    chip.append(sz);
   }
   list.append(chip);
  });
  turn.append(list);
 }
 if(String(text||'').trim()||!atts.length){
  const body=document.createElement('div');body.className='chat-turn-user-text';body.textContent=text||'';
  turn.append(body);
 }
 return turn;
}
function updateChatHeader(session){
 const titleEl=$('active-chat-title'),metaEl=$('active-chat-meta'),renameBtn=$('rename-chat-btn');
 if(!titleEl||!metaEl)return;
 if(session){
  titleEl.textContent=session.title||'Yeni sohbet';
  const msgCount=session.message_count!=null?session.message_count:(Array.isArray(session.messages)?session.messages.length:null);
  const parts=[];
  if(msgCount)parts.push(`${number(Math.ceil(msgCount/2))} soru`);
  if(session.model_name)parts.push(session.model_name);
  const tm=formatShortTime(session.updated_at);
  if(tm)parts.push(tm);
  metaEl.textContent=parts.join(' · ')||'Kalıcı sohbet oturumu';
  if(renameBtn)renameBtn.hidden=Boolean(session.is_read_only);
 }else{
  titleEl.textContent='Yeni sohbet';
  metaEl.textContent='Kalıcı kayıt · Sohbet seçin veya yeni soru yazın';
  if(renameBtn)renameBtn.hidden=true;
 }
}
const titleSyncTimers=new Map();
function scheduleAsyncTitleSync(sessionId){
 if(!sessionId)return;
 clearTimeout(titleSyncTimers.get(sessionId)?.timer);
 const sync={timer:null};
 const refresh=async(remaining)=>{
  await loadChatSessions();
  if(titleSyncTimers.get(sessionId)!==sync)return;
  const session=state.chatSessions.find(s=>s.id===sessionId);
  if(session&&state.activeSessionId===sessionId)updateChatHeader(session);
  if(session&&!session.title_locked&&session.title_source!=='auto_llm'&&remaining>1){
   sync.timer=setTimeout(()=>refresh(remaining-1),2500);
  }else{
   titleSyncTimers.delete(sessionId);
  }
 };
 const session=state.chatSessions.find(s=>s.id===sessionId);
 if(session&&!session.title_locked&&session.title_source!=='auto_llm'){
  titleSyncTimers.set(sessionId,sync);
  sync.timer=setTimeout(()=>refresh(6),1500);
 }else{
  titleSyncTimers.delete(sessionId);
 }
}
function closeAllChatSessionMenus(exceptMenu=null){
 document.querySelectorAll('#chat-sessions-list .chat-session-menu').forEach(menu=>{
  if(menu===exceptMenu)return;
  menu.hidden=true;
  const moreBtn=menu.parentElement?.querySelector('.chat-more-btn');
  if(moreBtn)moreBtn.setAttribute('aria-expanded','false');
 });
}
function renderChatSessionsList(){
 const listEl=$('chat-sessions-list');
 if(!listEl)return;
 const filterInput=$('chat-filter');
 const filter=(filterInput?filterInput.value:'').toLocaleLowerCase('tr-TR').trim();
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
  const subParts=[formatShortTime(s.updated_at),s.message_count?`${s.message_count} mesaj`:''].filter(Boolean);
  const subText=subParts.join(' · ')||s.preview||s.last_preview||'Boş sohbet';
  openBtn.title=`${s.title||'Yeni sohbet'} — ${subText}`;
  const sub=document.createElement('span');sub.className='chat-session-sub';
  sub.textContent=subText;
  openBtn.append(title,sub);
  openBtn.addEventListener('click',()=>{closeAllChatSessionMenus();openChatSession(s.id);});

  const moreBtn=document.createElement('button');moreBtn.type='button';moreBtn.className='chat-more-btn';
  moreBtn.title='Sohbet seçenekleri';
  moreBtn.setAttribute('aria-label',`${s.title||'Sohbet'} seçenekleri`);
  moreBtn.setAttribute('aria-haspopup','menu');
  moreBtn.setAttribute('aria-expanded','false');
  moreBtn.append(createSvgIcon([
   {tag:'circle',cx:12,cy:5,r:1.4,fill:'currentColor',stroke:'none'},
   {tag:'circle',cx:12,cy:12,r:1.4,fill:'currentColor',stroke:'none'},
   {tag:'circle',cx:12,cy:19,r:1.4,fill:'currentColor',stroke:'none'}
  ],'0 0 24 24',16));

  const menu=document.createElement('div');
  menu.className='chat-session-menu';
  menu.setAttribute('role','menu');
  menu.hidden=true;

  const renameBtn=document.createElement('button');
  renameBtn.type='button';
  renameBtn.className='chat-rename-btn';
  renameBtn.setAttribute('role','menuitem');
  renameBtn.textContent='Başlığı düzenle';
  renameBtn.addEventListener('click',e=>{
   e.stopPropagation();
   closeAllChatSessionMenus();
   renameChatSessionById(s.id,s.title||'Yeni sohbet');
  });

  const delBtn=document.createElement('button');
  delBtn.type='button';
  delBtn.className='chat-delete-btn';
  delBtn.setAttribute('role','menuitem');
  delBtn.title='Sohbeti sil';
  delBtn.setAttribute('aria-label',`${s.title||'Sohbet'} oturumunu sil`);
  delBtn.textContent='Sohbeti sil';
  delBtn.addEventListener('click',e=>{
   e.stopPropagation();
   closeAllChatSessionMenus();
   deleteChatSession(s.id);
  });

  moreBtn.addEventListener('click',e=>{
   e.stopPropagation();
   const willOpen=menu.hidden;
   closeAllChatSessionMenus(willOpen?menu:null);
   menu.classList.remove('open-up');
   menu.hidden=!willOpen;
   moreBtn.setAttribute('aria-expanded',String(willOpen));
   if(willOpen){
    const listRect=listEl.getBoundingClientRect();
    const menuRect=menu.getBoundingClientRect();
    if(menuRect.bottom>listRect.bottom-4){
     menu.classList.add('open-up');
    }
   }
  });

  menu.append(renameBtn,delBtn);
  item.append(openBtn,moreBtn,menu);
  listEl.append(item);
 });
}
async function loadChatSessions({restoreActive=false,signal}={}){
 try{
  const sessions=await api('/api/chats',undefined,undefined,{signal});
  state.chatSessions=Array.isArray(sessions)?sessions:[];
  if(restoreActive&&state.activeSessionId){
   const exists=state.chatSessions.some(s=>s.id===state.activeSessionId);
   if(exists)await openChatSession(state.activeSessionId,{navigate:false,signal});
   else startNewChat({focus:false});
  }else{
   renderChatSessionsList();
  }
 }catch(error){
  if(signal)throw error;
  const listEl=$('chat-sessions-list');
  if(listEl&&!state.chatSessions.length){
   const p=document.createElement('p');p.className='muted small';p.textContent='Sohbet geçmişi yüklenemedi.';
   listEl.replaceChildren(p);
  }
 }
}
async function syncPendingPersonTableTurn(session,taskId,thread,ans,fallbackQuestion,signal){
 if(!taskId||!thread)return;
 try{
  const path=`/api/person-table/${encodeURIComponent(taskId)}`;
  let info=await api(path,undefined,undefined,{signal}).catch(()=>null);
  let tries=0;
  while(!signal?.aborted&&info&&(info.status==='running'||!(info.payload&&info.payload.answer_text))&&tries<20){
   tries++;
   await new Promise(r=>setTimeout(r,250));
   info=await api(path,undefined,undefined,{signal}).catch(()=>info);
  }
  if(signal?.aborted||state.activeSessionId!==session.id)return;
  if(!info||(!info.task_id&&!info.found)||!info.payload||!info.payload.answer_text)return;
  const p=info.payload;
  const st=String(p.status||info.status||'partial').toLowerCase();
  if(st==='completed'||st==='cancelled'||st==='failed')clearPendingPftTask(taskId);
  else if(st==='partial')savePendingPftTask({taskId,sessionId:session&&session.id,question:p.question||fallbackQuestion||''});
  const boxes=Array.from(thread.querySelectorAll('.chat-turn.assistant'));
  let targetBox=boxes.length?boxes[boxes.length-1]:null;
  if(!targetBox){
   const empty=ans&&ans.querySelector('.empty-state');
   if(empty)ans.replaceChildren();
   targetBox=document.createElement('div');
   targetBox.className='chat-turn assistant';
   thread.insertBefore(targetBox,ans);
  }
  renderCompletedAnswer({
   question:p.question||fallbackQuestion||(session&&session.title)||'Kişi profil araştırması',
   messageId:p.message_id,
   answer:p.answer_text||'',
   meta:st==='partial'?'Kaynaklı Alan Tablosu · Kısmi (Toparlandı)':(st==='cancelled'?'Kaynaklı Alan Tablosu · İptal Edildi':(st==='needs_clarification'?'Kaynaklı Alan Tablosu · Seçim Bekleniyor':'Kaynaklı Alan Tablosu · Tamamlandı')),
   providerUsed:p.provider_used||'person_field_table_workflow',
   sources:Array.isArray(p.citations)?p.citations:[],
   notes:Array.isArray(p.security_notes)?p.security_notes:[],
   fileExports:Array.isArray(p.file_exports)?p.file_exports:[],
   status:st,
   coverage:p.coverage||{},
   calculations:Array.isArray(p.calculations)?p.calculations:[],
   warnings:Array.isArray(p.warnings)?p.warnings:[],
   interactiveCards:Array.isArray(p.interactive_cards)?p.interactive_cards:[],
   createdAt:new Date().toISOString(),
   target:targetBox
  });
 }catch{}
}
const answerRetryRequests=new WeakMap();

async function renderSessionIntoThread(session,{readOnly=false,signal}={}){
 if(!session)return;
 const messages=Array.isArray(session.messages)?session.messages:[];
 if(readOnly){
  setActiveSessionId(null);
  state.attachedFiles=[];
  renderComposerAttachments();
 }else{
  setActiveSessionId(session.id);
 }
 updateChatHeader({...session,message_count:messages.length});
 setInspectionMode((readOnly||session.is_foreign_owner)?{...session,is_read_only:Boolean(readOnly)}:null);
 renderChatSessionsList();
 const thread=$('chat-thread'),ans=$('answer');
 ans.className='answer';ans.replaceChildren();
 const frag=document.createDocumentFragment();
 let lastUserPrompt='',lastUserAttachments=[],lastAssistantMsg=null;
 if(!messages.length){
  ans.append(createEmptyStateEl());
 }else{
  messages.forEach(m=>{
   if(m.role==='user'){
    lastUserPrompt=m.content||'';
    lastUserAttachments=Array.isArray(m.attachments)?m.attachments:[];
    frag.append(createUserTurnEl(m.content,m.created_at,lastUserAttachments));
   }else{
    lastAssistantMsg=m;
    const box=document.createElement('div');box.className='chat-turn assistant';
    if(!readOnly&&(lastUserPrompt||lastUserAttachments.length)){
     answerRetryRequests.set(box,{question:lastUserPrompt,attachments:lastUserAttachments,sessionId:session.id});
    }
    const cites=Array.isArray(m.citations)?m.citations:[];
    renderCompletedAnswer({
     question:lastUserPrompt||session.title||'Araştırma',
     messageId:m.id,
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
     target:box
    });
    frag.append(box);
   }
  });
 }
 frag.append(ans);
 thread.replaceChildren(frag);
 if(!readOnly){
  const msgTaskId=lastAssistantMsg&&lastAssistantMsg.coverage&&lastAssistantMsg.coverage.resumable_person_table_task_id;
  const storedPft=loadPendingPftTask();
  const storedTaskId=(storedPft&&(!storedPft.sessionId||storedPft.sessionId===session.id))?storedPft.taskId:null;
  const syncTaskId=msgTaskId||session.pending_person_table_task_id||storedTaskId;
  if(syncTaskId){
   await syncPendingPersonTableTurn(session,syncTaskId,thread,ans,lastUserPrompt||(storedPft&&storedPft.question)||'',signal);
  }
 }
}
async function openChatSession(sessionId,{navigate=true,signal}={}){
 if(state.chatBusy){notice('Yanıt tamamlanırken sohbet değiştirilemez.',true);return;}
 try{
  const session=await api(`/api/chats/${encodeURIComponent(sessionId)}`,undefined,undefined,{signal});
  if(navigate)show('research');
  await renderSessionIntoThread(session,{readOnly:Boolean(session.is_read_only),signal});
  signal?.throwIfAborted();
 }catch(error){
  if(signal)throw error;
  notice(error.message,true);
 }
}
function startNewChat({focus=true}={}){
 if(state.chatBusy){notice('Devam eden yanıt tamamlanana kadar bekleyin.',true);return;}
 setInspectionMode(null);
 setActiveSessionId(null);
 updateChatHeader(null);
 state.attachedFiles=[];
 renderComposerAttachments();
 closeAttachPopover();
 const ans=$('answer');
 ans.className='answer';
 ans.replaceChildren(createEmptyStateEl());
 const threadEl=$('chat-thread');
 if(threadEl)threadEl.replaceChildren(ans);
 renderChatSessionsList();
 const queryEl=$('query');
 if(queryEl){
  queryEl.style.height='';
  updateComposerSubmitState();
  if(focus)queryEl.focus();
 }
}
 async function renameChatSessionById(sessionId, currentTitle=''){
  if(!sessionId)return;
  const next=window.prompt('Sohbet başlığını düzenleyin:',String(currentTitle||''));
  if(next==null||!next.trim())return;
  try{
   const updated=await api(`/api/chats/${encodeURIComponent(sessionId)}/rename`,{title:next.trim()});
   if(sessionId===state.activeSessionId)updateChatHeader(updated);
   await loadChatSessions();
   notice('Sohbet başlığı güncellendi.');
  }catch(error){
   notice(error.message,true);
  }
 }
 async function renameActiveChat(){
  if(!state.activeSessionId)return;
  const activeTitleEl=$('active-chat-title');
  const current=(activeTitleEl&&activeTitleEl.textContent)||'';
  await renameChatSessionById(state.activeSessionId,current);
 }
 const deletingChatIds=new Set();
 async function deleteChatSession(sessionId){
  if(!sessionId||deletingChatIds.has(sessionId))return;
  deletingChatIds.add(sessionId);
  const wasActiveBusy=Boolean(state.chatBusy&&sessionId===state.activeSessionId);
  try{
   if(wasActiveBusy){
    if(state.activeTaskId){
     await fetch(`/api/tasks/${encodeURIComponent(state.activeTaskId)}/cancel`,{method:'POST'}).catch(()=>{});
    }
    await fetch(`/api/chats/${encodeURIComponent(sessionId)}/cancel`,{method:'POST'}).catch(()=>{});
   }
   await api(`/api/chats/${encodeURIComponent(sessionId)}`,undefined,'DELETE');
   if(wasActiveBusy&&state.activeAbortController){
    try{state.activeAbortController.abort('session_deleted');}catch{}
   }
   if(sessionId===state.activeSessionId){
    if(state.chatBusy)state.chatBusy=false;
    startNewChat({focus:false});
   }
   await loadChatSessions();
   notice('Sohbet silindi.');
  }catch(error){
   if(error&&error.status===404){
    if(wasActiveBusy&&state.activeAbortController){
     try{state.activeAbortController.abort('session_deleted');}catch{}
    }
    if(sessionId===state.activeSessionId){
     if(state.chatBusy)state.chatBusy=false;
     startNewChat({focus:false});
    }
    await loadChatSessions().catch(()=>{});
    notice('Sohbet başka bir sekmede zaten silinmişti; liste güncellendi.');
    return;
   }
   if(error&&(error.status===503||error.code==='database_busy')){
    const waitSec=error.retryAfter||2;
    notice(`Veritabanı geçici olarak meşgul (indeksleme kilidi). Sohbet silinmedi; ${waitSec} sn sonra yeniden deneyin.`,true);
    return;
   }
   notice((error&&error.message)||'Sohbet silinemedi; oturum korundu.',true);
  }finally{
   deletingChatIds.delete(sessionId);
  }
 }
 function createIzLoaderEl(size=22){
  const ns='http://www.w3.org/2000/svg';
  const svg=document.createElementNS(ns,'svg');
  svg.setAttribute('class','iz-loader');
  svg.setAttribute('width',String(size));
  svg.setAttribute('height',String(size));
  svg.setAttribute('viewBox','0 0 48 48');
  svg.setAttribute('aria-hidden','true');

  const drill=document.createElementNS(ns,'g');
  drill.setAttribute('class','drill');
  const head=document.createElementNS(ns,'rect');
  head.setAttribute('class','iz-loader-head');
  head.setAttribute('x','21');head.setAttribute('y','3');head.setAttribute('width','6');head.setAttribute('height','6');head.setAttribute('rx','1');
  const shaft=document.createElementNS(ns,'rect');
  shaft.setAttribute('class','iz-loader-shaft');
  shaft.setAttribute('x','21');shaft.setAttribute('y','12');shaft.setAttribute('width','6');shaft.setAttribute('height','20');shaft.setAttribute('rx','1');
  const bit=document.createElementNS(ns,'path');
  bit.setAttribute('class','iz-loader-bit');
  bit.setAttribute('d','M24 25 L15 28 L33 32 L15 36 L24 42 L29 36 L24 25 Z');
  drill.append(head,shaft,bit);

  const waves=document.createElementNS(ns,'g');
  waves.setAttribute('stroke-width','2');
  waves.setAttribute('stroke-linecap','round');
  waves.setAttribute('fill','none');
  const ground=document.createElementNS(ns,'path');
  ground.setAttribute('class','iz-loader-ground');
  ground.setAttribute('d','M5 39 H13 M35 39 H43');
  const wave=document.createElementNS(ns,'path');
  wave.setAttribute('class','wave iz-loader-wave');
  wave.setAttribute('d','M9 44 H16 M32 44 H39');
  waves.append(ground,wave);

  svg.append(drill,waves);
  return svg;
 }
 function createLoadingMarkEl(){
  const spinner=document.createElement('span');
  spinner.className='loading-mark';
  spinner.setAttribute('aria-hidden','true');
  spinner.append(createIzLoaderEl(22));
  return spinner;
 }
 async function resumeBulkResearchTask(bulkTaskId,host,questionText){
  if(!bulkTaskId||!host||state.chatBusy)return;
  state.chatBusy=true;
  const panel=createLiveActivityPanel();
  const statusText=panel.statusText;statusText.textContent='Toplu araştırma kaldığı yerden sürdürülüyor…';
  const liveBody=document.createElement('div');liveBody.className='answer-content';
  host.replaceChildren(panel.el,liveBody);
  let donePayload=null,streamedText='',latestSources=[],streamErr=null;
  try{
   await streamNdjson(`/api/bulk-research/${encodeURIComponent(bulkTaskId)}/resume`,{save_to_desktop:false},ev=>{
    if(ev.type==='status'){
     showActivityStatus(statusText,ev);
     panel.setPhaseTimings(ev.phase_timings_ms);
    }else if(ev.type==='sources'){
     latestSources=Array.isArray(ev.sources)?ev.sources:[];
    }else if(ev.type==='token'){
     streamedText+=ev.delta||'';
     if(streamedText)liveBody.replaceChildren(renderAnswer(streamedText,latestSources));
    }else if(ev.type==='error'){
     streamErr=ev.message||'Sürdürme sırasında hata oluştu.';
    }else if(ev.type==='done'){
     donePayload=ev.payload||{};
    }
   });
   if(donePayload){
    const effCov={...(donePayload.coverage||{})};
    if(!effCov.phase_timings_ms&&panel.getPhaseTimings())effCov.phase_timings_ms=panel.getPhaseTimings();
    if(!(Number(effCov.elapsed_ms||0)>0))effCov.elapsed_ms=panel.getElapsedMs();
    renderCompletedAnswer({
     question:donePayload.question||questionText||'Toplu araştırma',
     messageId:donePayload.message_id,
     answer:donePayload.answer_text||streamedText,
     meta:donePayload.status==='partial'?'Kanıtlı Toplu Araştırma · Kısmi':'Kanıtlı Toplu Araştırma · Excel Hazır',
     providerUsed:donePayload.provider_used||'bulk_research_pipeline',
     sources:donePayload.citations||latestSources,
     notes:donePayload.security_notes||[],
     fileExports:donePayload.file_exports||[],
     status:donePayload.status||'completed',
     coverage:effCov,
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
   panel.stop();
   state.chatBusy=false;
  }
 }
 async function resumePersonTableTask(pftTaskId,host,questionText){
  if(!pftTaskId||!host||state.chatBusy||state.activeResumingTaskIds.has(pftTaskId))return;
  state.activeResumingTaskIds.add(pftTaskId);
  state.chatBusy=true;
  const abortController=new AbortController();
  const cancelBtn=$('query-cancel-btn');
  state.activeAbortController=abortController;
  state.activeTaskId=pftTaskId;
  state.activePftTaskId=pftTaskId;
  savePendingPftTask({taskId:pftTaskId,sessionId:state.activeSessionId,question:questionText||''});
  let cancelledByUser=false;
  const panel=createLiveActivityPanel();
  const {statusText,heartbeatBadge}=panel;
  statusText.textContent='Kişi listesi doğrulaması kaldığı satırdan sürdürülüyor…';
  const liveBody=document.createElement('div');liveBody.className='answer-content';
  host.replaceChildren(panel.el,liveBody);
  const onCancelClick=()=>{
   cancelledByUser=true;
   if(cancelBtn)cancelBtn.disabled=true;
   statusText.textContent='Görev durduruluyor…';
   fetch(`/api/tasks/${encodeURIComponent(pftTaskId)}/cancel`,{method:'POST'}).catch(()=>{});
   try{abortController.abort('user_cancelled');}catch{}
  };
  if(cancelBtn){
   cancelBtn.hidden=false;
   cancelBtn.disabled=false;
   cancelBtn.addEventListener('click',onCancelClick);
  }
  const submitBtnEl=$('query-submit-btn');
  if(submitBtnEl)submitBtnEl.hidden=true;
  let donePayload=null,cancelledPayload=null,streamCancelled=false,streamedText='',latestSources=[],streamErr=null,hbCount=0;
  try{
   await streamNdjson(`/api/person-table/${encodeURIComponent(pftTaskId)}/resume`,{},ev=>{
    if(ev.type==='status'){
     showActivityStatus(statusText,ev);
     panel.setPhaseTimings(ev.phase_timings_ms);
    }else if(ev.type==='heartbeat'){
     hbCount+=1;
     const sec=Math.max(0,Math.round(Number(ev.elapsed_ms||0)/1000));
     heartbeatBadge.hidden=false;
     heartbeatBadge.textContent='Canlı';
      console.debug('[Asistan] Akış sürüyor', {seconds:sec, count:hbCount});
    }else if(ev.type==='sources'){
     latestSources=Array.isArray(ev.sources)?ev.sources:[];
    }else if(ev.type==='token'){
     streamedText+=ev.delta||'';
     if(streamedText)liveBody.replaceChildren(renderAnswer(streamedText,latestSources));
    }else if(ev.type==='error'){
     streamErr=ev.message||'Sürdürme sırasında hata oluştu.';
    }else if(ev.type==='cancelled'){
     streamCancelled=true;
     cancelledPayload=ev.payload||null;
     streamErr=ev.message||'Görev durduruldu.';
     statusText.textContent='Görev durduruldu';
    }else if(ev.type==='done'){
     donePayload=ev.payload||{};
    }
   },{signal:abortController.signal});
   const finalPayload=donePayload||cancelledPayload;
   if(finalPayload){
    const finalStatus=finalPayload.status||(streamCancelled||cancelledByUser?'cancelled':'completed');
    if(finalStatus==='partial')savePendingPftTask({taskId:pftTaskId,sessionId:state.activeSessionId,question:finalPayload.question||questionText||''});
    else clearPendingPftTask(pftTaskId);
    const effCov={...(finalPayload.coverage||{})};
    if(!effCov.phase_timings_ms&&panel.getPhaseTimings())effCov.phase_timings_ms=panel.getPhaseTimings();
    if(!(Number(effCov.elapsed_ms||0)>0))effCov.elapsed_ms=panel.getElapsedMs();
    renderCompletedAnswer({
     question:finalPayload.question||questionText||'Kişi listesi alan tablosu',
     messageId:finalPayload.message_id,
     answer:finalPayload.answer_text||streamedText||(finalStatus==='cancelled'?'Görev kullanıcı tarafından durduruldu.':''),
     meta:finalStatus==='partial'?'Kaynaklı Alan Tablosu · Kısmi':(finalStatus==='cancelled'?'Kaynaklı Alan Tablosu · İptal Edildi':(finalStatus==='needs_clarification'?'Kaynaklı Alan Tablosu · Seçim Bekleniyor':'Kaynaklı Alan Tablosu · Tamamlandı')),
     providerUsed:finalPayload.provider_used||'person_field_table_workflow',
     sources:finalPayload.citations||latestSources,
     notes:finalPayload.security_notes||[],
     fileExports:finalPayload.file_exports||[],
     status:finalStatus,
     coverage:effCov,
     calculations:finalPayload.calculations||[],
     warnings:finalPayload.warnings||[],
     interactiveCards:Array.isArray(finalPayload.interactive_cards)?finalPayload.interactive_cards:[],
     taskId:finalPayload.task_id||pftTaskId,
     createdAt:new Date().toISOString(),
     target:host
    });
    await loadChatSessions().catch(()=>{});
   }else if(streamCancelled||cancelledByUser){
    clearPendingPftTask(pftTaskId);
    const info=await api(`/api/person-table/${encodeURIComponent(pftTaskId)}`).catch(()=>null);
    const p=info&&info.payload?info.payload:null;
    renderCompletedAnswer({
     question:(p&&p.question)||questionText||'Kişi listesi alan tablosu',
     answer:(p&&p.answer_text)||streamedText||'Görev kullanıcı tarafından durduruldu.',
     meta:'Kaynaklı Alan Tablosu · İptal Edildi',
     providerUsed:(p&&p.provider_used)||'person_field_table_workflow',
     sources:(p&&p.citations)||latestSources,
     notes:(p&&p.security_notes)||[],
     status:(p&&p.status)||'cancelled',
     coverage:(p&&p.coverage)||{},
     warnings:(p&&p.warnings)||[streamErr||'Görev durduruldu.'],
     taskId:pftTaskId,
     createdAt:new Date().toISOString(),
     target:host
    });
   }else if(streamErr){
    notice(streamErr,true);
   }
  }catch(err){
   if(state.pageUnloading){
    savePendingPftTask({taskId:pftTaskId,sessionId:state.activeSessionId,question:questionText||''});
   }else if(cancelledByUser||(err&&err.name==='AbortError')){
    clearPendingPftTask(pftTaskId);
    const info=await api(`/api/person-table/${encodeURIComponent(pftTaskId)}`).catch(()=>null);
    const p=info&&info.payload?info.payload:null;
    if(p){
     renderCompletedAnswer({
      question:p.question||questionText||'Kişi listesi alan tablosu',
      answer:p.answer_text||'Görev durduruldu.',
      meta:'Kaynaklı Alan Tablosu · İptal Edildi',
      providerUsed:p.provider_used||'person_field_table_workflow',
      sources:p.citations||latestSources,
      notes:p.security_notes||[],
      status:p.status||'cancelled',
      coverage:p.coverage||{},
      warnings:p.warnings||[],
      taskId:pftTaskId,
      createdAt:new Date().toISOString(),
      target:host
     });
    }
   }else{
    notice((err&&err.message)||'Görev devam ettirilemedi.',true);
   }
  }finally{
   panel.stop();
   if(cancelBtn){cancelBtn.removeEventListener('click',onCancelClick);cancelBtn.hidden=true;cancelBtn.disabled=false;}
   if(submitBtnEl){submitBtnEl.hidden=false;submitBtnEl.disabled=false;}
   state.activeResumingTaskIds.delete(pftTaskId);
   state.activeAbortController=null;
   state.activeTaskId=null;
   state.activePftTaskId=null;
   state.chatBusy=false;
  }
 }
 function formatDurationShort(ms){
  const totalSec=Math.max(0,Math.round(Number(ms||0)/1000));
  if(totalSec<60)return `${totalSec} sn`;
  const mins=Math.floor(totalSec/60);
  const secs=totalSec%60;
  return secs?`${mins} dk ${secs} sn`:`${mins} dk`;
 }
 const activityPhases={
  archive_search:['Arşiv aranıyor…','Arşiv araması'],
  document_read:['Belgeler inceleniyor…','Belge okuma'],
  answer_generation:['Yanıt üretiliyor…','Yanıt üretme'],
  verification:['Yanıt doğrulanıyor…','Doğrulama'],
  planning:['Model sonraki adımı değerlendiriyor…','Model planlama']
 };
 function showActivityStatus(element,event){
  const phase=event.phase||({search:'archive_search',read:'document_read',validate:'verification'})[event.stage];
  if(phase)element.dataset.phase=phase;
  else delete element.dataset.phase;
  if(event.stage)element.dataset.stage=event.stage;
  const progress=event.progress;
  const label=activityPhases[phase]?.[0];
  let count='';
  if(phase==='document_read'){
   if(progress?.candidate_docs_total!=null)count=`${progress.scanned_docs||0}/${progress.candidate_docs_total} belge`;
   else if(event.docs_read>0)count=`${event.docs_read} belge okundu`;
  }
  element.textContent=count?`${label.replace(/…$/,'')} · ${count}`:label||event.message||'Araştırma sürüyor…';
  element.title=event.message||'';
 }
 function updatePhaseTimingList(list,timings){
  list.replaceChildren();
  Object.entries(activityPhases).forEach(([phase,[,label]])=>{
   const ms=timings?.[phase];
   if(typeof ms!=='number'||!Number.isFinite(ms)||ms<0)return;
   const item=document.createElement('div');item.dataset.phase=phase;
   const term=document.createElement('dt');term.textContent=label;
   const value=document.createElement('dd');
   value.textContent=ms<1?'<1 ms':ms<1000?`${Math.round(ms)} ms`:ms<60000
    ?`${(ms/1000).toLocaleString('tr-TR',{maximumFractionDigits:1})} sn`:formatDurationShort(ms);
   item.append(term,value);list.append(item);
  });
  list.hidden=!list.childElementCount;
 }
 const activityToolIcons=new Map([
  ['run_python','m5 7 5 5-5 5m8 0h6'],
  ['search_archive','M3 5h12v4H3zM4 9v10h6m-3-7h4M19 15a3 3 0 1 1-6 0 3 3 0 0 1 6 0zm-1 2 3 3'],
  ['review_archive_scope','M3 5h18v4H3zM5 9v11h14V9m-10 6 2 2 4-4'],
  ['find_archive_documents','M3 19V5h6l2 3h10v11z'],
  ['read_archive_document','M6 3h8l4 4v14H6zM14 3v5h4m-9 4h6m-6 4h6'],
  ['search_archive_tables','M3 5h18v14H3zm0 5h18m-18 4h18M9 5v14m6-14v14'],
  ['calculate_archive_table','M6 3h12v18H6zm3 5h6m-6 4h1m4 0h1m-6 4h1m4 0h1'],
  ['web_search','M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0zM3 12h18m-9-9c-5 5-5 13 0 18 5-5 5-13 0-18z'],
  ['list_inbox_emails','M3 14 6 5h12l3 9v5H3zm0 0h5l2 2h4l2-2h5'],
  ['search_emails','M13 18H3V6h18v5M3 7l9 6 9-6m-2 10a3 3 0 1 1-6 0 3 3 0 0 1 6 0zm-1 2 3 3'],
  ['get_current_time','M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0zm-9-5v5l3 2'],
  ['recall_session_history','M3 5v5h5m-5 0a9 9 0 1 1 1 7m8-10v5l3 2'],
  ['edit_session_draft','M11 5H5v14h14v-6m-9 2 1-4 7-7 3 3-7 7z'],
  ['edit_uploaded_word','M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M9 13h6M9 17h4'],
  ['edit_uploaded_workbook','M3 5h18v14H3zm0 5h18m-18 4h18M9 5v14m6-14v14']
 ]);
 function isWordInspectAction(item){
  return Boolean(item&&item.kind==='action'&&item.tool==='edit_uploaded_word'&&(item.status||'ok')==='ok'&&/incelendi/i.test(String(item.text||'')));
 }
 function coalesceActivityLog(actLog){
  const out=[];
  let activeInspect=null;
  (Array.isArray(actLog)?actLog:[]).forEach(item=>{
   if(!item)return;
   if(isWordInspectAction(item)){
    if(activeInspect){
     activeInspect._groupCount+=1;
     activeInspect.text=`Word belgesi incelendi (${activeInspect._groupCount} adım)`;
    }else{
     activeInspect={...item,_groupCount:1};
     out.push(activeInspect);
    }
    return;
   }
   if(item.kind==='action')activeInspect=null;
   out.push(item);
  });
  return out;
 }
 function buildActivityItemEl(item){
  const kind=String(item&&item.kind||'action');
  const txt=String(item&&item.text||'').trim();
  if(!txt)return null;
  if(kind==='note'){
   const p=document.createElement('p');
   p.className='activity-note';
   p.textContent=txt;
   return p;
  }
  const chip=document.createElement('div');
  chip.className='activity-action-chip';
  if(item&&item.status)chip.dataset.status=String(item.status);
  const icon=createSvgIcon(activityToolIcons.get(item.tool)||'M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01','0 0 24 24',16);
  icon.classList.add('activity-action-icon');
  const label=document.createElement('span');
  label.className='activity-action-text';
  label.textContent=txt;
  chip.append(icon,label);
  return chip;
 }
 function buildCompletedActivityBlock(coverage,thinking){
  const cov=(coverage&&typeof coverage==='object')?coverage:{};
  const actLog=coalesceActivityLog(cov.activity_log);
  const elapsedMs=Number(cov.elapsed_ms||0);
  const cleanThink=String(thinking||'').trim();
  const timings=document.createElement('dl');timings.className='activity-phase-timings';
  updatePhaseTimingList(timings,cov.phase_timings_ms);
  if(!actLog.length&&!cleanThink&&!(elapsedMs>0)&&timings.hidden)return null;
  const details=document.createElement('details');
  details.className='assistant-activity is-done';
  const summary=document.createElement('summary');
  summary.className='assistant-activity-summary';
  const actionCount=actLog.filter(x=>x&&x.kind==='action').length;
  const titleSpan=document.createElement('span');
  titleSpan.className='activity-summary-label';
  if(elapsedMs>0){
   const dur=formatDurationShort(elapsedMs);
   titleSpan.textContent=actionCount>0?`${dur} çalıştı · ${actionCount} işlem`:`${dur} çalıştı`;
  }else if(actionCount>0){
   titleSpan.textContent=`${actionCount} işlem tamamlandı`;
  }else{
   titleSpan.textContent='Düşünce ve çalışma adımları';
  }
  const chev=document.createElement('span');
  chev.className='activity-chevron';
  chev.setAttribute('aria-hidden','true');
  chev.textContent='⌄';
  summary.append(titleSpan,chev);
  details.append(summary);
  if(!timings.hidden)details.append(timings);
  if(actLog.length||cleanThink){
   const timeline=document.createElement('div');
   timeline.className='activity-timeline';
   actLog.forEach(item=>{
    const el=buildActivityItemEl(item);
    if(el)timeline.append(el);
   });
   if(cleanThink){
    const thinkBox=document.createElement('details');
    thinkBox.className='activity-thinking';
    const thinkSum=document.createElement('summary');
    thinkSum.textContent='Model düşünce süreci';
    const thinkPre=document.createElement('pre');
    thinkPre.className='activity-thinking-body';
    thinkPre.textContent=cleanThink;
    thinkBox.append(thinkSum,thinkPre);
    timeline.append(thinkBox);
   }
   details.append(timeline);
  }else if(timings.hidden){
   details.classList.add('is-empty');
  }
  return details;
 }
 function createLiveActivityPanel(){
  const startedAt=Date.now();
  const details=document.createElement('details');
  details.className='assistant-activity is-live';
  details.open=true;
  const summary=document.createElement('summary');
  summary.className='assistant-activity-summary stream-status';
  const spinner=createLoadingMarkEl();
  const statusText=document.createElement('span');
  statusText.className='activity-status-text';
  statusText.textContent='Yanıt hazırlanıyor…';
  const timerEl=document.createElement('span');
  timerEl.className='activity-timer';
  timerEl.textContent='0 sn';
  const heartbeatBadge=document.createElement('span');
  heartbeatBadge.className='stream-heartbeat';
  heartbeatBadge.hidden=true;
  const draftBadge=document.createElement('span');
  draftBadge.className='draft-badge';
  draftBadge.textContent='Taslak yanıt üretiliyor (henüz doğrulanmadı)';
  const chev=document.createElement('span');
  chev.className='activity-chevron';
  chev.setAttribute('aria-hidden','true');
  chev.textContent='⌄';
  summary.append(spinner,statusText,timerEl,heartbeatBadge,draftBadge,chev);
  const timeline=document.createElement('div');
  timeline.className='activity-timeline';
  timeline.hidden=true;
  const timingsList=document.createElement('dl');timingsList.className='activity-phase-timings';timingsList.hidden=true;
  details.append(summary,timingsList,timeline);

  let thinkDetails=null,thinkPre=null,thinkingText='';
  let phaseTimings=null;
  let lastWordInspect=null;
  const localLog=[];
  const timerHandle=setInterval(()=>{
   timerEl.textContent=formatDurationShort(Date.now()-startedAt);
  },1000);
  const ensureVisible=()=>{if(timeline.hidden)timeline.hidden=false;};
  return {
   el:details,
   statusText,
   heartbeatBadge,
   setPhaseTimings(timings){
    if(!timings)return;
    phaseTimings={...timings};updatePhaseTimingList(timingsList,phaseTimings);
   },
   getPhaseTimings(){return phaseTimings;},
   addNote(text){
    const clean=String(text||'').trim();
    if(!clean)return;
    localLog.push({kind:'note',text:clean,elapsed_ms:Date.now()-startedAt});
    const el=buildActivityItemEl({kind:'note',text:clean});
    if(el){ensureVisible();timeline.insertBefore(el,thinkDetails);}
   },
   addAction(summaryTxt,toolName='',status='ok'){
    const clean=String(summaryTxt||'').trim();
    if(!clean)return;
    const item={kind:'action',text:clean,tool:toolName,status,elapsed_ms:Date.now()-startedAt};
    if(isWordInspectAction(item)&&lastWordInspect){
     lastWordInspect.count+=1;
     const mergedText=`Word belgesi incelendi (${lastWordInspect.count} adım)`;
     lastWordInspect.entry.text=mergedText;
     lastWordInspect.labelEl.textContent=mergedText;
     return;
    }
    localLog.push(item);
    const el=buildActivityItemEl(item);
    if(el){
     ensureVisible();
     timeline.insertBefore(el,thinkDetails);
     if(isWordInspectAction(item)){
      const labelEl=el.querySelector('.activity-action-text');
      if(labelEl)lastWordInspect={entry:item,labelEl,count:1};
     }else{
      lastWordInspect=null;
     }
    }
   },
   appendThinking(delta){
    const chunk=String(delta||'');
    if(!chunk)return;
    thinkingText+=chunk;
    if(!thinkDetails){
     thinkDetails=document.createElement('details');
     thinkDetails.className='activity-thinking';
     const tSum=document.createElement('summary');
     tSum.textContent='Model düşünce süreci';
     thinkPre=document.createElement('pre');
     thinkPre.className='activity-thinking-body';
     thinkDetails.append(tSum,thinkPre);
     ensureVisible();
     timeline.append(thinkDetails);
    }
    thinkPre.textContent=thinkingText;
   },
   getThinkingText(){return thinkingText;},
   getLocalLog(){return localLog.slice();},
   getElapsedMs(){return Math.max(0,Date.now()-startedAt);},
   stop(){clearInterval(timerHandle);}
  };
 }
 const partialActionLabels={project:'Projeyi Seç',compare:'Sürümleri Karşılaştır',reprocess:'Belgeyi Yeniden İşle'};
 function attachPartialActions(container,messageId,sessionId){
  const url=`/api/chats/${encodeURIComponent(sessionId)}/partial-actions/${messageId}`;
  api(url).then(actions=>{
   if(!container.isConnected||state.activeSessionId!==sessionId)return;
   for(const [action,label] of Object.entries(partialActionLabels)){
    const options=actions[action];
    if(!options?.length)continue;
    const button=document.createElement('button');button.type='button';button.className='button secondary';button.textContent=label;
    let sending=false;
    const run=async(event,option)=>{
     if(state.activeSessionId!==sessionId||state.chatBusy||sending)return;
     sending=true;
     try{await submitQuery(event,{message_id:messageId,action,doc_id:option.doc_id,label:`${label} · ${option.label}`});}
     finally{sending=false;}
    };
    if(options.length===1){
     button.addEventListener('click',event=>run(event,options[0]));
     container.append(button);
     continue;
    }
    const group=document.createElement('div');group.className='partial-action-options';group.hidden=true;
    const select=document.createElement('select');select.setAttribute('aria-label',label);
    select.append(new Option(action==='project'?'Proje seçin':'Belge seçin',''));
    options.forEach((option,index)=>select.append(new Option(option.label,String(index))));
    const confirm=document.createElement('button');confirm.type='button';confirm.className='button secondary';confirm.textContent='Devam et';confirm.disabled=true;
    select.addEventListener('change',()=>{confirm.disabled=!select.value;});
    confirm.addEventListener('click',event=>{if(select.value)run(event,options[Number(select.value)]);});
    button.setAttribute('aria-expanded','false');
    button.addEventListener('click',()=>{
     group.hidden=!group.hidden;button.setAttribute('aria-expanded',String(!group.hidden));
     if(!group.hidden)select.focus();
    });
    group.append(select,confirm);container.append(button,group);
   }
   container.hidden=!container.childElementCount;
  }).catch(()=>{});
 }
 function renderCompletedAnswer({question,answer,meta,providerUsed='',sources,notes,thinking='',executedScripts,pdfExport,fileExports,status='completed',coverage={},calculations=[],warnings=[],interactiveCards=[],createdAt,target,messageId=null}){
  if(sources?.length)answer=stripDuplicateSources(answer);
  const host=target||$('answer');
  if(messageId)host.dataset.messageId=String(messageId);
  else delete host.dataset.messageId;
  const frag=document.createDocumentFragment();
  const normStatus=String(status||'completed').toLowerCase();
  const effCoverage=(coverage&&typeof coverage==='object')?{...coverage}:{};
  if(providerUsed&&!effCoverage.provider_used)effCoverage.provider_used=providerUsed;
  const rawCards=Array.isArray(interactiveCards)?interactiveCards:[];
  const hasPendingCard=normStatus==='needs_clarification'||rawCards.some(c=>c&&String(c.status||'pending').toLowerCase()!=='answered');
  const hasVaultSource=Boolean(
   effCoverage.knowledge_type==='vault'
   ||Number(effCoverage.vault_sources_count||0)>0
   ||(Array.isArray(sources)&&sources.some(s=>s&&(s.source_type==='vault'||s.vault_entry_id)))
  );
  const contractCanExport=effCoverage.response_sections?.actions?.can_export_report;
  const canExport=normStatus!=='failed'&&normStatus!=='cancelled'&&!hasPendingCard&&contractCanExport!==false&&!hasVaultSource;
  const taskId=effCoverage.task_id||null;
  const head=document.createElement('div');head.className='chat-turn-head';
  const who=document.createElement('span');who.textContent=createdAt?`Asistan · ${formatShortTime(createdAt)}`:'Asistan';
  head.append(who);
  frag.append(head);
  const rawExports=Array.isArray(fileExports)&&fileExports.length?fileExports:(pdfExport?[pdfExport]:[]);
  const readyExports=canExport?rawExports.filter(f=>f?.download_url&&f.validation?.valid!==false):[];
  const statusMap={completed:'Yanıt tamamlandı',partial:'Kısmi yanıt',failed:'Yanıt tamamlanamadı',cancelled:'İptal edildi',needs_clarification:'Açıklama gerekli'};
  const scopeMap={archive:'Arşiv kaynaklı',attached:'Ekli dosya',general:'Genel bilgi',web:'Web kaynaklı',vault:'Şifre kasası',mixed:'Arşiv + Web'};
  const label=document.createElement('div');label.className='meta';
  const badges=document.createElement('span');badges.className='contract-badges';
  const stPill=document.createElement('span');stPill.className=`status-pill status-${statusMap[normStatus]?normStatus:'partial'}`;stPill.textContent=statusMap[normStatus]||normStatus;
  badges.append(stPill);
  if(effCoverage.knowledge_type){
   const scPill=document.createElement('span');scPill.className='status-pill scope-pill';scPill.textContent=scopeMap[effCoverage.knowledge_type]||effCoverage.knowledge_type;
   badges.append(scPill);
  }
  const sourced=Array.isArray(sources)&&sources.some(s=>s?.doc_id||s?.url);
  const showVerification=Boolean(effCoverage.validation_rejected||effCoverage.missing_evidence||sourced&&effCoverage.verified!=null);
  if(showVerification){
   const verified=sourced&&normStatus==='completed'&&effCoverage.verified===true&&effCoverage.numeric_verified!==false&&effCoverage.semantic_verified!==false;
   const pill=document.createElement('span');pill.className=`status-pill verification-pill status-${verified?'completed':'partial'}`;
   pill.textContent=verified?'Kanıt doğrulandı':'Kanıt doğrulaması eksik';
   badges.append(pill);
  }
  const fileStatus=document.createElement('span');fileStatus.className='status-pill file-status-pill';
  const showFileStatus=(files,rejected=false)=>{
   fileStatus.hidden=!files.length&&!rejected;
   fileStatus.classList.toggle('status-completed',Boolean(files.length));
   fileStatus.classList.toggle('status-failed',!files.length&&rejected);
   host.classList.toggle('has-alert-status',normStatus!=='completed'||showVerification||!fileStatus.hidden);
   const name=String(files[0]?.file_name||files[0]?.download_url||'').toLowerCase();
   fileStatus.textContent=files.length>1?`${files.length} dosya hazır`:files.length===1?(name.endsWith('.pdf')?'PDF hazır':/\.(xlsx?|csv)$/.test(name)?'Excel dosyası hazır':'Dosya hazır'):'Dosya doğrulanamadı';
  };
  showFileStatus(readyExports,Boolean(effCoverage.validation_rejected)||normStatus==='failed'||rawExports.some(f=>f?.validation?.valid===false));
  badges.append(fileStatus);
  label.append(badges);
  frag.append(label);
  if(normStatus==='partial'||effCoverage.validation_rejected){
   const reason=effCoverage.row_progress?.conflict_count>0?'Bazı değerler kaynaklar arasında çelişiyor.':
    effCoverage.missing_evidence?'Yanıtın bir bölümü için yeterli kanıt bulunamadı.':
    effCoverage.truncated?'Yanıt tamamlanmadan akış kesildi.':
    effCoverage.validation_rejected||effCoverage.numeric_verified===false||effCoverage.semantic_verified===false?'Bazı bilgiler kaynaklarla doğrulanamadı.':'';
   if(reason){const note=document.createElement('p');note.className='muted answer-status-note';note.textContent=reason;frag.append(note);}
  }

 const activityEl=buildCompletedActivityBlock(effCoverage,thinking);
 if(activityEl)frag.append(activityEl);

 // 1. Kısa Cevap / Ana Yanıt
 const shortSec=document.createElement('section');shortSec.className='answer-section answer-section-primary';
 const answerContent=renderAnswer((normStatus==='failed'?userFacingIssue(answer):answer)||'Yanıt içeriği boş.',Array.isArray(sources)?sources:[],readyExports);
 const inlineLinkedUrls=new Set(
  Array.from(answerContent.querySelectorAll('a.inline-export-link[href]')).map(a=>a.getAttribute('href'))
 );
 const remainingExports=readyExports.filter(f=>!inlineLinkedUrls.has(f.download_url));
 remainingExports.forEach(f=>answerContent.append(buildPdfBanner(f)));
 shortSec.append(answerContent);
 frag.append(shortSec);

 if(effCoverage.continued_from_message_id){
  const prev=document.createElement('button');prev.type='button';prev.className='text-button';prev.textContent='Önceki yanıta dön';
  prev.addEventListener('click',()=>{
   const origin=Array.from($('chat-thread').querySelectorAll('[data-message-id]')).find(
    el=>Number(el.dataset.messageId)===Number(effCoverage.continued_from_message_id)
   );
   const evidence=origin?.querySelector('.answer-evidence-bar');
   if(evidence)evidence.open=true;
   origin?.scrollIntoView({block:'nearest'});
   evidence?.querySelector('summary')?.focus({preventScroll:true});
  });
  frag.append(prev);
 }

 if(normStatus==='partial'&&messageId&&state.activeSessionId&&canAccessArchive()&&!state.activeInspectionSession?.is_read_only){
  const actions=document.createElement('div');actions.className='partial-actions';actions.hidden=true;
  frag.append(actions);attachPartialActions(actions,messageId,state.activeSessionId);
 }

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
 }else if((normStatus==='needs_clarification'&&!effCoverage.text_clarification)||cardRenderFailure){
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
  const evSec=document.createElement('details');evSec.open=hasPendingCard;evSec.className='answer-section answer-evidence-bar';
  const evTitle=document.createElement('summary');evTitle.className='section-mini-title';evTitle.textContent=`Kanıtlar (${sources.length})`;
  const evList=document.createElement('div');evList.className='evidence-chips';
  sources.forEach(s=>{
   const name=s.file_name||s.title||s.url||'Kaynak';
   const loc=[citationLocationLabel(s),s.version_id!=null?`v${s.version_id}`:''].filter(Boolean).join(' · ');
   const chipLabel=loc?`${name} (${loc})`:name;
   if(s.doc_id){
    const btn=document.createElement('button');btn.type='button';btn.className='evidence-chip';btn.textContent=`${chipLabel} ↗`;
    btn.addEventListener('click',()=>openCitation(s));
    evList.append(btn);
   }else if(citationHref(s)){
    const a=document.createElement('a');a.className='evidence-chip';a.href=citationHref(s);a.target='_blank';a.rel='noopener noreferrer';a.textContent=`${chipLabel} ↗`;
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
 if(Array.isArray(calculations)) calculations=calculations.filter(c=>String(c?.operation||'').toUpperCase()!=='PYTHON_EXEC');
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
  const detail=document.createElement('details'); detail.className='reply-disclosure';
  const summary=document.createElement('summary'); summary.textContent='Hesaplama ayrıntıları';
  detail.append(summary,calcSec);frag.append(detail);
 }

 // 4. Kapsam ve Eksikler (yalnızca tarayıcı konsoluna yazdırılır; kullanıcıya kapsam/hata kutusu gösterilmez)
 const cleanWarnings=Array.isArray(warnings)?warnings.filter(w=>String(w||'').trim()):[];
 const scopeParts=[];
 if(coverage&&coverage.knowledge_type)scopeParts.push(`Bilgi türü: ${scopeMap[coverage.knowledge_type]||coverage.knowledge_type}`);
 if(coverage&&coverage.row_progress&&coverage.row_progress.total_rows){
  const rp=coverage.row_progress;
  const rpParts=[
   `Kişi kapsamı: ${rp.checked_count||0}/${rp.total_rows} kontrol edildi`,
   `${rp.verified_count||0} kaynakla doğrulandı`
  ];
  if(rp.user_declared_count)rpParts.push(`${rp.user_declared_count} kullanıcı beyanı`);
  if(rp.conflict_count)rpParts.push(`${rp.conflict_count} çelişkili`);
  if(rp.unreadable_count)rpParts.push(`${rp.unreadable_count} okunamadı`);
  if(rp.not_found_count)rpParts.push(`${rp.not_found_count} bulunamadı`);
  if(rp.unchecked_count)rpParts.push(`${rp.unchecked_count} kontrol edilmedi`);
  scopeParts.push(rpParts.join(' · '));
 }
 if(coverage&&coverage.sources_count!=null)scopeParts.push(`Kaynak: ${coverage.sources_count}`);
 if(coverage&&Array.isArray(coverage.document_coverage)&&coverage.document_coverage.length){
  const dc=coverage.document_coverage[0];
  if(dc&&dc.total_chars)scopeParts.push(`Belge kapsamı: %${Math.round((dc.coverage_ratio||0)*100)} (${dc.covered_chars}/${dc.total_chars} kr.)`);
 }
 if(coverage&&coverage.missing_evidence)scopeParts.push('Eksik kanıt bildirildi');
 if(coverage&&coverage.truncated)scopeParts.push('Akış kesildi');
 const hasRichCoverage=Boolean(
  coverage&&(
   (coverage.row_progress&&coverage.row_progress.total_rows)
   ||(Array.isArray(coverage.document_coverage)&&coverage.document_coverage.length)
   ||coverage.missing_evidence
   ||coverage.truncated
  )
 );
 if(cleanWarnings.length||normStatus!=='completed'||hasRichCoverage){
  if(typeof console!=='undefined'){
   const logPayload={
    status:normStatus,
    scope:scopeParts,
    warnings:cleanWarnings,
    coverage:effCoverage
   };
   if(normStatus==='failed'&&console.error)console.error('[Asistan] Kapsam / Akış Hatası:',logPayload);
   else if(cleanWarnings.length&&console.warn)console.warn('[Asistan] Kapsam / Uyarı:',logPayload);
   else if(console.info)console.info('[Asistan] Kapsam Özeti:',logPayload);
  }
 }

 // 5. İşlemler
 const pdfHolder=document.createElement('div');pdfHolder.className='answer-content';
 frag.append(pdfHolder);

 const retryRequest=answerRetryRequests.get(host);
 if(answer||retryRequest){
  const actions=document.createElement('div');actions.className='answer-actions';
  const createSvgIcon=(paths)=>{
   const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
   svg.setAttribute('viewBox','0 0 24 24');
   svg.setAttribute('width','16');
   svg.setAttribute('height','16');
   svg.setAttribute('fill','none');
   svg.setAttribute('stroke','currentColor');
   svg.setAttribute('stroke-width','1.9');
   svg.setAttribute('stroke-linecap','round');
   svg.setAttribute('stroke-linejoin','round');
   svg.setAttribute('aria-hidden','true');
   paths.forEach(([tag,attrs])=>{
    const el=document.createElementNS('http://www.w3.org/2000/svg',tag);
    Object.entries(attrs).forEach(([k,v])=>el.setAttribute(k,v));
    svg.append(el);
   });
   return svg;
  };
  const firstArchive=Array.isArray(sources)?sources.find(s=>s&&s.doc_id):null;
  const qNorm=(question||'').toLocaleLowerCase('tr-TR');
  const btnCopy=document.createElement('button');btnCopy.type='button';btnCopy.className='answer-icon-btn';
  btnCopy.setAttribute('aria-label','Metni Kopyala');btnCopy.title='Kopyala';
  btnCopy.append(createSvgIcon([['rect',{x:'9',y:'9',width:'13',height:'13',rx:'2'}],['path',{d:'M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1'}]]));
  btnCopy.addEventListener('click',async()=>{try{await navigator.clipboard.writeText(answer);notice('Yanıt panoya kopyalandı.');}catch{notice('Panoya kopyalanamadı.',true);}});
  actions.append(btnCopy);
  const btnSpeak=document.createElement('button');btnSpeak.type='button';btnSpeak.className='answer-icon-btn answer-speak-btn';
  btnSpeak.setAttribute('aria-label','Yanıtı sesli oku');btnSpeak.setAttribute('aria-pressed','false');btnSpeak.title='Sesli oku';
  btnSpeak.append(createSvgIcon([['polygon',{points:'11 5 6 9 2 9 2 15 6 15 11 19 11 5'}],['path',{d:'M15.54 8.46a5 5 0 0 1 0 7.07'}],['path',{d:'M19.07 4.93a10 10 0 0 1 0 14.14'}]]));
  btnSpeak.addEventListener('click',()=>{if(typeof voiceToggleSpeak==='function')voiceToggleSpeak(answer,btnSpeak);});
  actions.append(btnSpeak);
  if(retryRequest&&!state.activeInspectionSession?.is_read_only){
   const retry=document.createElement('button');retry.type='button';retry.className='text-button answer-retry-btn';
   retry.textContent='Tekrar dene';
   retry.addEventListener('click',async event=>{
    if(state.chatBusy||retryRequest.sessionId!==state.activeSessionId)return;
    retry.disabled=true;
    try{await submitQuery(event,retryRequest.continuation||null,retryRequest);}
    finally{retry.disabled=false;}
   });
   actions.append(retry);
  }
  if(messageId&&state.activeSessionId&&!state.activeInspectionSession?.is_read_only){
   const sessionId=state.activeSessionId;
   const report=document.createElement('button');report.type='button';report.className='text-button answer-feedback-trigger';report.textContent='Sorun Bildir';
   report.addEventListener('click',()=>openAnswerFeedback(sessionId,messageId));actions.append(report);
  }
  if(firstArchive&&!hasPendingCard){
   const btnOpenSrc=document.createElement('button');btnOpenSrc.type='button';btnOpenSrc.className='button secondary';btnOpenSrc.textContent='Kaynağı Aç';
   btnOpenSrc.addEventListener('click',()=>openCitation(firstArchive));
   actions.append(btnOpenSrc);
  }
  if(canExport){
   const exportWrap=document.createElement('div');exportWrap.className='answer-export-group';
   exportWrap.hidden=true;
   const layoutSelect=document.createElement('select');layoutSelect.className='pdf-layout-select';layoutSelect.setAttribute('aria-label','PDF düzeni');
   [['plain','PDF Düzeni: Sade Belge'],['official_letter','PDF Düzeni: Resmî Yazışma'],['form','PDF Düzeni: Form / Tablo'],['table_only','PDF Düzeni: Sadece Tablo'],['corporate','PDF Düzeni: Kurumsal Rapor']].forEach(([val,lbl])=>{
    const opt=document.createElement('option');opt.value=val;opt.textContent=lbl;layoutSelect.append(opt);
   });
   if(/sadece tablo|yaln[ıi]zca tablo|yaln[ıi]z tablo|s[ıi]rf tablo/.test(qNorm))layoutSelect.value='table_only';
   else if(/kurumsal rapor|kurumsal pdf|kurumsal [sş]ablon|y[oö]netici [oö]zet|resmi rapor|denetim raporu|rapor manifesti/.test(qNorm))layoutSelect.value='corporate';
   else if(/atama formu|g[oö]revlendirme formu|bilgileri tablo halinde|tablo halinde|tablo [sş]eklinde|form d[uü]zeni|form olarak|formu haz[ıi]rla/.test(qNorm))layoutSelect.value='form';
   else if(/atama yaz[ıi]s[ıi]|g[oö]revlendirme yaz[ıi]s[ıi]|resm[îiı] yaz[ıi]|yaz[ıi][sş]ma d[uü]zeni/.test(qNorm))layoutSelect.value='official_letter';
   else layoutSelect.value='plain';
   const btnPdf=document.createElement('button');btnPdf.type='button';btnPdf.className='button secondary';btnPdf.textContent='PDF İndir';
   const btnExcel=document.createElement('button');btnExcel.type='button';btnExcel.className='button secondary';btnExcel.textContent='Excel İndir';
   const btnDesktop=document.createElement('button');btnDesktop.type='button';btnDesktop.className='button secondary';btnDesktop.textContent='Masaüstüne Kaydet';
   const headingMatch=(answer||'').match(/^\s*#{1,6}\s+(.+?)\s*$/m);
   const activeChatTitleEl=$('active-chat-title');
   const pdfTitle=((headingMatch&&headingMatch[1])||question||(activeChatTitleEl&&activeChatTitleEl.textContent)||'Belge').trim().slice(0,100);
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
      showFileStatus([res]);
      if(!saveDesktop){const a=document.createElement('a');a.href=res.download_url;a.download=res.file_name;a.click();}
      else notice(`PDF masaüstüne kaydedildi: ${res.desktop_path}`);
     }catch(err){notice(err.message,true);}finally{btnPdf.disabled=false;btnDesktop.disabled=false;layoutSelect.disabled=false;}
    };
    const runExcel=async()=>{
     btnExcel.disabled=true;
     try{
      const res=await api('/api/export/excel',{title:pdfTitle,status:normStatus,warnings:cleanWarnings,coverage:effCoverage,calculations:cleanCalcs,citations:Array.isArray(sources)?sources:[],task_id:taskId});
      pdfHolder.replaceChildren(buildPdfBanner(res));
      showFileStatus([res]);
      const a=document.createElement('a');a.href=res.download_url;a.download=res.file_name;a.click();
     }catch(err){notice(err.message,true);}finally{btnExcel.disabled=false;}
    };
    btnPdf.addEventListener('click',()=>runPdf(false));
    btnExcel.addEventListener('click',runExcel);
    btnDesktop.addEventListener('click',()=>runPdf(true));
    exportWrap.append(layoutSelect,btnPdf,btnExcel,btnDesktop);
    {
     const btnExpToggle=document.createElement('button');btnExpToggle.type='button';btnExpToggle.className='answer-icon-btn';
     btnExpToggle.setAttribute('aria-label','Dışa aktar');btnExpToggle.title='PDF / Excel olarak indir';
     btnExpToggle.append(createSvgIcon([['path',{d:'M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4'}],['polyline',{points:'7 10 12 15 17 10'}],['line',{x1:'12',y1:'15',x2:'12',y2:'3'}]]));
     btnExpToggle.setAttribute('aria-expanded','false');
     btnExpToggle.addEventListener('click',()=>{exportWrap.hidden=!exportWrap.hidden;btnExpToggle.setAttribute('aria-expanded',String(!exportWrap.hidden));});
     actions.append(btnExpToggle);
    }
    actions.append(exportWrap);
   }
   if(effCoverage.resumable_bulk_task_id&&normStatus==='partial'){
    const btnResume=document.createElement('button');btnResume.type='button';btnResume.className='button primary-cta';btnResume.textContent='Devam et';
    btnResume.addEventListener('click',()=>resumeBulkResearchTask(effCoverage.resumable_bulk_task_id,host,question));
    actions.append(btnResume);
   }
   if(effCoverage.resumable_person_table_task_id&&normStatus==='partial'){
    const btnResumePft=document.createElement('button');btnResumePft.type='button';btnResumePft.className='button primary-cta';btnResumePft.textContent='Devam et';
    btnResumePft.addEventListener('click',()=>resumePersonTableTask(effCoverage.resumable_person_table_task_id,host,question));
    actions.append(btnResumePft);
   }
   frag.append(actions);
  }

  if (meta || notes?.length || executedScripts?.length) {
   console.debug('[Asistan] Yanıt tamamlandı', {provider:providerUsed, status:normStatus,
    noteCount:notes?.length || 0, exitCodes:(executedScripts || []).map(run=>run.returncode)});
  }
  host.replaceChildren(frag);
 }
 async function recoverOrReconnectPersonTableTask(taskId,host,questionText){
  if(!taskId||!host)return;
  try{
   let info=await api(`/api/person-table/${encodeURIComponent(taskId)}`).catch(()=>null);
   let tries=0;
   while(info&&info.status==='running'&&tries<8){
    tries++;
    await new Promise(r=>setTimeout(r,350));
    info=await api(`/api/person-table/${encodeURIComponent(taskId)}`).catch(()=>info);
   }
   if(!info||(!info.task_id&&!info.found))return;
   const st=String((info.payload&&info.payload.status)||info.status||'').toLowerCase();
   if(info.payload){
    renderCompletedAnswer({
     question:info.payload.question||questionText||'Kişi profil araştırması',
     answer:info.payload.answer_text||'',
     meta:st==='partial'?'Kaynaklı Alan Tablosu · Kısmi (Toparlandı)':(st==='cancelled'?'Kaynaklı Alan Tablosu · İptal Edildi':'Kaynaklı Alan Tablosu · Tamamlandı'),
     providerUsed:info.payload.provider_used||'person_field_table_workflow',
     sources:Array.isArray(info.payload.citations)?info.payload.citations:[],
     notes:Array.isArray(info.payload.security_notes)?info.payload.security_notes:[],
     fileExports:Array.isArray(info.payload.file_exports)?info.payload.file_exports:[],
     status:st||'partial',
     coverage:info.payload.coverage||{},
     calculations:Array.isArray(info.payload.calculations)?info.payload.calculations:[],
     warnings:Array.isArray(info.payload.warnings)?info.payload.warnings:[],
     interactiveCards:Array.isArray(info.payload.interactive_cards)?info.payload.interactive_cards:[],
     createdAt:new Date().toISOString(),
     target:host
    });
   }
   if(st==='completed'||st==='cancelled'||st==='failed'){
    clearPendingPftTask(taskId);
    await loadChatSessions().catch(()=>{});
    return;
   }
   if(st==='partial'&&!state.activeResumingTaskIds.has(taskId)){
    savePendingPftTask({taskId,sessionId:state.activeSessionId,question:questionText||''});
    await resumePersonTableTask(taskId,host,questionText);
   }
  }catch{}
 }
 function resetActiveQueryTracking(){
  state.activeTaskId=null;
  state.activePftTaskId=null;
 }
 function cancelServerActiveWork(taskId,sessionId,{keepalive=false}={}){
  const tid=taskId?String(taskId):'';
  const sid=sessionId?String(sessionId):'';
  if(sid)state.cancelPreviousOnSessionId=sid;
  const reqs=[];
  if(tid)reqs.push(fetch(`/api/tasks/${encodeURIComponent(tid)}/cancel`,{method:'POST',keepalive}).catch(()=>{}));
  if(sid)reqs.push(fetch(`/api/chats/${encodeURIComponent(sid)}/cancel`,{method:'POST',keepalive}).catch(()=>{}));
  if(!reqs.length)return Promise.resolve();
  const combined=Promise.all(reqs).finally(()=>{if(state.pendingCancelPromise===combined)state.pendingCancelPromise=null;});
  state.pendingCancelPromise=combined;
  return combined;
 }
 function markActivePftTask(taskId,question){
  const effId=taskId||state.activeTaskId;
  state.activePftTaskId=effId;
  if(effId)savePendingPftTask({taskId:effId,sessionId:state.activeSessionId,question});
 }
 function currentActivePftTaskId(){
  return state.activePftTaskId;
 }
 async function submitQuery(event,continuation=null,retryRequest=null){
  event.preventDefault();
  if(state.chatBusy)return;
  if(state.activeInspectionSession&&state.activeInspectionSession.is_read_only){
   notice('İnceleme modunda salt okunur sohbete mesaj gönderilemez. Kendi sohbetlerinize dönün.',true);
   return;
  }
  closeAttachPopover();
  const queryEl=$('query');
  if(typeof voiceState!=='undefined'&&voiceState.dictation&&voiceState.dictation.targetEl===queryEl&&typeof stopVoiceDictation==='function'){
   await stopVoiceDictation({skipFocus:true}).catch(()=>{});
  }
  const q=retryRequest?.question??(continuation?.label||queryEl.value.trim());
  const readyAtts=retryRequest ? retryRequest.attachments.filter(f=>f?.attachment_id)
   : continuation?[]:(state.attachedFiles||[]).filter(f=>f.status==='ready'&&f.attachment_id);
  const hasUploading=(state.attachedFiles||[]).some(f=>f.status==='uploading');
  if(hasUploading&&!continuation&&!retryRequest){notice('Dosya yüklemesi tamamlanana kadar bekleyin.',true);return;}
  if(retryRequest&&readyAtts.length!==retryRequest.attachments.length){
   notice('Özgün isteğin bazı ekleri artık erişilebilir değil. Dosyaları yeniden yükleyin.',true);return;
  }
  if(!q&&!readyAtts.length)return;
  if(state.pendingCancelPromise){
   await Promise.race([state.pendingCancelPromise,new Promise(r=>setTimeout(r,500))]);
  }
  const sentAttachments=readyAtts.map(a=>({...a}));
  const qFormEl=$('query-form');
  const button=qFormEl.querySelector('button[type=submit]');
  const cancelBtn=$('query-cancel-btn');
  const abortController=new AbortController();
  state.chatBusy=true;button.disabled=true;
  state.activeAbortController=abortController;
  resetActiveQueryTracking();
  let cancelledByUser=false;
  let statusTextEl=null;
  let pendingReconnect=null;
  const onCancelClick=()=>{
   cancelledByUser=true;
   if(cancelBtn)cancelBtn.disabled=true;
   if(statusTextEl)statusTextEl.textContent='Görev durduruluyor…';
   cancelServerActiveWork(state.activeTaskId,state.activeSessionId);
   try{abortController.abort('user_cancelled');}catch{}
  };
  if(cancelBtn){
   cancelBtn.hidden=false;
   cancelBtn.disabled=false;
   cancelBtn.addEventListener('click',onCancelClick);
  }
  button.hidden=true;
  const choice=$('local-model-select').value||'@cloud';
  const cloud=choice==='@cloud'||choice==='@gemini'||choice.startsWith('api:');
  const mode=cloud?'assistant_cloud':'assistant';
  const selectedModel=cloud?getActiveModelSummary().variant:choice;
  const providerNames={local_qwen3:'Paylaşılan model',cloud_gemini:'Bulut modeli (Gemini)',cloud_api:'Bulut modeli (API)',python_analytics:'Kaynak hücrelerle hesaplama',research_agent:'Kaynak araştırması',deterministic_analytics:'Kesin tablo analizi',knowledge_graph:'Bilgi grafı',official_document_workflow:'Resmî Belge Asistanı',general_pdf_workflow:'Belge Hazırlama Asistanı',bulk_research_pipeline:'Kanıtlı Toplu Araştırma',person_field_table_workflow:'Kaynaklı Alan Tablosu',extractive_fallback:'Model yanıtı alınamadı · Kaynak alıntıları',none:'Yeterli kanıt bulunamadı'};
  const thread=$('chat-thread'),ans=$('answer');
  let turnBox=null,streamedTextState='',latestSourcesState=[],livePanel=null;
  const mergeActivityCoverage=rawCov=>{
   const cov=(rawCov&&typeof rawCov==='object')?{...rawCov}:{};
   if((!Array.isArray(cov.activity_log)||!cov.activity_log.length)&&livePanel){
    const l=livePanel.getLocalLog();
    if(l.length)cov.activity_log=l;
   }
   if(!(Number(cov.elapsed_ms||0)>0)&&livePanel){
    cov.elapsed_ms=livePanel.getElapsedMs();
   }
   if(!cov.phase_timings_ms&&livePanel?.getPhaseTimings())cov.phase_timings_ms=livePanel.getPhaseTimings();
   return cov;
  };
  const syncPersistedAssistantTurn=async()=>{
   if(!state.activeSessionId||state.pageUnloading)return null;
   try{
    const sess=await api(`/api/chats/${encodeURIComponent(state.activeSessionId)}`).catch(()=>null);
    const msgs=Array.isArray(sess?.messages)?sess.messages:[];
    const last=msgs.length?msgs[msgs.length-1]:null;
    return last&&last.role==='assistant'?last:null;
   }catch{return null;}
  };
  try{
   if(!state.activeSessionId){
    const created=await api('/api/chats',{mode,model_name:selectedModel});
    setActiveSessionId(created.id);
   }
   const prevTurn=ans.querySelector('.chat-turn.assistant');
   if(prevTurn)thread.insertBefore(prevTurn,ans);
   ans.replaceChildren();
   thread.insertBefore(createUserTurnEl(q,new Date().toISOString(),sentAttachments),ans);
   if(!continuation&&!retryRequest){
    queryEl.value='';
    queryEl.style.height='';
    state.attachedFiles=(state.attachedFiles||[]).filter(f=>f.status==='uploading');
    renderComposerAttachments();
    if(qFormEl)qFormEl.classList.remove('has-text');
   }
   turnBox=document.createElement('div');turnBox.className='chat-turn assistant';
   answerRetryRequests.set(turnBox,{question:q,attachments:sentAttachments,sessionId:state.activeSessionId,continuation});
   ans.append(turnBox);
   ans.setAttribute('aria-busy','true');
   turnBox.scrollIntoView({block:'nearest'});
   {
    const endpoint='/api/assistant/stream';
    const payload={question:q,prefer_cloud:cloud,session_id:state.activeSessionId,allow_archive_search:canAccessArchive()};
    if(state.activeSessionId&&state.cancelPreviousOnSessionId===state.activeSessionId){
     payload.cancel_previous=true;
     state.cancelPreviousOnSessionId=null;
    }
    if(continuation){
     const {message_id,action,doc_id}=continuation;
     payload.continuation={message_id,action,doc_id};
    }
    if(sentAttachments.length){
     payload.attachment_ids=sentAttachments.map(a=>a.attachment_id);
    }
    if(choice.startsWith('api:'))payload.cloud_model=choice;
    else if(choice==='@gemini')payload.cloud_model='gemini';
    if(!cloud){
     if(selectedModel)payload.local_model=selectedModel;
     payload.think_mode=$('chat-think-toggle').checked;
    }
    livePanel=createLiveActivityPanel();
    const statusText=livePanel.statusText;
    statusTextEl=statusText;
    const heartbeatBadge=livePanel.heartbeatBadge;
    const liveBody=document.createElement('div');liveBody.className='answer-content';
    turnBox.replaceChildren(livePanel.el,liveBody);
    let donePayload=null,cancelledPayload=null,cancelledEventMeta=null,errorEventMeta=null,streamFinalMessageId=null,streamError=null,streamCancelled=false,lastRenderAt=0,ctxInfo=null,metaModel=null,metaThink=null,hbCount=0;
    const flushPreview=(force=false)=>{
     const now=Date.now();if(!force&&now-lastRenderAt<70)return;lastRenderAt=now;
     if(streamedTextState)liveBody.replaceChildren(renderAnswer(streamedTextState,latestSourcesState));
    };
    await streamNdjson(endpoint,payload,ev=>{
     if(ev.task_id)state.activeTaskId=ev.task_id;
     if(ev.type==='session'&&ev.session_id){
      setActiveSessionId(ev.session_id);
      const chatTitleEl=$('active-chat-title');
      if(ev.title&&chatTitleEl)chatTitleEl.textContent=ev.title;
      const renameBtnEl=$('rename-chat-btn');
      if(renameBtnEl)renameBtnEl.hidden=false;
     }
     else if(ev.type==='status'){
      if(ev.person_index!=null||ev.docs_read!=null){
       markActivePftTask(ev.task_id,q);
      }
      showActivityStatus(statusText,ev);
      livePanel.setPhaseTimings(ev.phase_timings_ms);
     }
     else if(ev.type==='progress_note'){
      livePanel.addNote(ev.text||ev.message||'');
     }
     else if(ev.type==='tool_result'){
      livePanel.addAction(ev.summary||ev.message||ev.tool||'',ev.tool||'',ev.status||'ok');
      livePanel.setPhaseTimings(ev.phase_timings_ms);
     }
     else if(ev.type==='heartbeat'){
      hbCount+=1;
      markActivePftTask(ev.task_id,q);
      const sec=Math.max(0,Math.round(Number(ev.elapsed_ms||0)/1000));
      heartbeatBadge.hidden=false;
      heartbeatBadge.textContent='Canlı';
      console.debug('[Asistan] Akış sürüyor', {seconds:sec, count:hbCount});
     }
     else if(ev.type==='meta'){
      ctxInfo=ev.num_ctx?`context: ${number(ev.num_ctx)}`:null;
      if(ev.model)metaModel=ev.model;
      if(typeof ev.think==='boolean')metaThink=ev.think;
     }
     else if(ev.type==='sources'){latestSourcesState=Array.isArray(ev.sources)?ev.sources:[];}
     else if(ev.type==='thinking'){
      if(!statusText.dataset.phase)statusText.textContent='Düşünüyor…';
      if(ev.delta)livePanel.appendThinking(ev.delta);
     }
     else if(ev.type==='token'){streamedTextState+=ev.delta||'';flushPreview(false);}
     else if(ev.type==='error'){errorEventMeta=ev;if(ev.message_id!=null)streamFinalMessageId=ev.message_id;streamError=ev.message||'Akış sırasında beklenmeyen bir hata oluştu.';statusText.textContent='Hata oluştu';}
     else if(ev.type==='cancelled'){cancelledEventMeta=ev;streamCancelled=true;cancelledPayload=ev.payload||null;if(ev.message_id!=null)streamFinalMessageId=ev.message_id;else if(ev.payload&&ev.payload.message_id!=null)streamFinalMessageId=ev.payload.message_id;streamError=ev.message||'Görev durduruldu.';statusText.textContent='Görev durduruldu';}
     else if(ev.type==='done'){donePayload=ev.payload||{};}
    },{signal:abortController.signal});
    livePanel.stop();
    flushPreview(true);
    if(donePayload){
     {
      const doneStatus=donePayload.status||'completed';
      if(doneStatus==='partial'&&donePayload.coverage&&donePayload.coverage.resumable_person_table_task_id){
       savePendingPftTask({taskId:donePayload.coverage.resumable_person_table_task_id,sessionId:state.activeSessionId,question:q});
      }else{
       clearPendingPftTask(donePayload.task_id||state.activeTaskId);
      }
      const baseProvider=providerNames[donePayload.provider_used]||donePayload.provider_used||'yerel';
      const baseMeta=metaModel||baseProvider;
      const metaParts=[baseMeta];
      if(typeof metaThink==='boolean')metaParts.push(`Düşünme: ${metaThink?'Açık':'Kapalı'}`);
      if(ctxInfo)metaParts.push(ctxInfo);
      renderCompletedAnswer({question:q,messageId:donePayload.message_id,answer:donePayload.answer_text||streamedTextState,meta:metaParts.join(' · '),providerUsed:donePayload.provider_used||'',sources:donePayload.citations||[],notes:donePayload.security_notes||[],thinking:donePayload.thinking||livePanel.getThinkingText(),executedScripts:donePayload.executed_scripts||[],pdfExport:donePayload.pdf_export,fileExports:donePayload.file_exports||[],status:doneStatus,coverage:mergeActivityCoverage(donePayload.coverage),calculations:donePayload.calculations||[],warnings:donePayload.warnings||[],interactiveCards:Array.isArray(donePayload.interactive_cards)?donePayload.interactive_cards:[],taskId:donePayload.task_id||state.activeTaskId,createdAt:new Date().toISOString(),target:turnBox});
     }
    }else if(streamCancelled||cancelledByUser){
     const activePftId=currentActivePftTaskId();
     clearPendingPftTask(activePftId||state.activeTaskId);
     let effCancel=cancelledPayload;
     if(!effCancel&&activePftId){
      await new Promise(r=>setTimeout(r,180));
      const info=await api(`/api/person-table/${encodeURIComponent(activePftId)}`).catch(()=>null);
      if(info&&info.payload)effCancel=info.payload;
     }
     let persistedCancel=null;
     if(!effCancel&&!activePftId&&streamFinalMessageId==null){
      persistedCancel=await syncPersistedAssistantTurn();
     }
     const cancelMsgId=(effCancel&&effCancel.message_id)||streamFinalMessageId||(persistedCancel&&persistedCancel.id)||null;
     const cancelAnswer=(effCancel&&effCancel.answer_text)||(persistedCancel&&persistedCancel.content)||(cancelledEventMeta&&cancelledEventMeta.answer_text)||streamedTextState||(cancelledEventMeta&&cancelledEventMeta.message)||'Görev kullanıcı isteğiyle iptal edildi.';
     renderCompletedAnswer({question:q,messageId:cancelMsgId,answer:cancelAnswer,meta:(persistedCancel&&persistedCancel.meta)||'İptal edildi',providerUsed:(effCancel&&effCancel.provider_used)||(persistedCancel&&persistedCancel.provider_used)||'cancelled',sources:(effCancel&&effCancel.citations)||(persistedCancel&&persistedCancel.citations)||latestSourcesState,notes:(effCancel&&effCancel.security_notes)||(persistedCancel&&persistedCancel.notes)||[],thinking:(effCancel&&effCancel.thinking)||(persistedCancel&&persistedCancel.thinking)||livePanel.getThinkingText(),status:(effCancel&&effCancel.status)||(persistedCancel&&persistedCancel.status)||'cancelled',coverage:mergeActivityCoverage((effCancel&&effCancel.coverage)||(persistedCancel&&persistedCancel.coverage)),warnings:(effCancel&&effCancel.warnings)||(persistedCancel&&persistedCancel.warnings)||[streamError||'Görev tamamlanmadan durduruldu.'],taskId:(effCancel&&effCancel.task_id)||(cancelledEventMeta&&cancelledEventMeta.task_id)||state.activeTaskId,createdAt:(persistedCancel&&persistedCancel.created_at)||new Date().toISOString(),target:turnBox});
    }else if(streamError){
     if(!currentActivePftTaskId())await cancelServerActiveWork(state.activeTaskId,state.activeSessionId);
     clearPendingPftTask(currentActivePftTaskId()||state.activeTaskId);
     let persistedErr=null;
     if(streamFinalMessageId==null){
      persistedErr=await syncPersistedAssistantTurn();
     }
     const errMsgId=streamFinalMessageId||(persistedErr&&persistedErr.id)||null;
     const errTaskId=(errorEventMeta&&errorEventMeta.task_id)||state.activeTaskId;
     const errAnswer=(errorEventMeta&&errorEventMeta.answer_text)||(persistedErr&&persistedErr.content)||streamedTextState||streamError;
     renderCompletedAnswer({question:q,messageId:errMsgId,answer:errAnswer,meta:(persistedErr&&persistedErr.meta)||'Akış hatası',providerUsed:(persistedErr&&persistedErr.provider_used)||'stream_error',sources:(persistedErr&&persistedErr.citations)||latestSourcesState,notes:(persistedErr&&persistedErr.notes)||[],thinking:(persistedErr&&persistedErr.thinking)||livePanel.getThinkingText(),status:(persistedErr&&persistedErr.status)||'failed',coverage:mergeActivityCoverage(persistedErr&&persistedErr.coverage),warnings:(persistedErr&&persistedErr.warnings)||[streamError],taskId:errTaskId,createdAt:(persistedErr&&persistedErr.created_at)||new Date().toISOString(),target:turnBox});
    }else{
     const activePftId=currentActivePftTaskId();
     let persistedInt=null;
     if(activePftId){
      pendingReconnect={taskId:activePftId,host:turnBox,question:q};
     }else{
      await cancelServerActiveWork(state.activeTaskId,state.activeSessionId);
      persistedInt=await syncPersistedAssistantTurn();
     }
     renderCompletedAnswer({question:q,messageId:(persistedInt&&persistedInt.id)||null,answer:(persistedInt&&persistedInt.content)||streamedTextState||'Yanıt akışı tamamlanamadan kesildi. Lütfen yeniden deneyin.',meta:(persistedInt&&persistedInt.meta)||'Kesilmiş akış',providerUsed:(persistedInt&&persistedInt.provider_used)||'stream_interrupted',sources:(persistedInt&&persistedInt.citations)||latestSourcesState,notes:(persistedInt&&persistedInt.notes)||[],thinking:(persistedInt&&persistedInt.thinking)||livePanel.getThinkingText(),status:(persistedInt&&persistedInt.status)||'failed',coverage:mergeActivityCoverage(persistedInt&&persistedInt.coverage),warnings:(persistedInt&&persistedInt.warnings)||['Yanıt akışı tamamlanamadan kesildi. Lütfen yeniden deneyin.'],taskId:state.activeTaskId,createdAt:(persistedInt&&persistedInt.created_at)||new Date().toISOString(),target:turnBox});
    }
   }
   await loadChatSessions();
   const activeMeta=state.chatSessions.find(s=>s.id===state.activeSessionId);
   if(activeMeta)updateChatHeader(activeMeta);
   scheduleAsyncTitleSync(state.activeSessionId);
  }catch(error){
   const activePftId=currentActivePftTaskId();
   if(state.pageUnloading){
    if(activePftId)savePendingPftTask({taskId:activePftId,sessionId:state.activeSessionId,question:q});
   }else{
   const isAbort=Boolean((error&&error.name==='AbortError')||cancelledByUser);
   if(isAbort||cancelledByUser){
    if(!cancelledByUser)await cancelServerActiveWork(state.activeTaskId,state.activeSessionId);
    else if(state.pendingCancelPromise)await Promise.race([state.pendingCancelPromise,new Promise(r=>setTimeout(r,300))]);
    clearPendingPftTask(activePftId||state.activeTaskId);
    let effCancel=null;
    if(activePftId){
     await new Promise(r=>setTimeout(r,180));
     const info=await api(`/api/person-table/${encodeURIComponent(activePftId)}`).catch(()=>null);
     if(info&&info.payload)effCancel=info.payload;
    }
    let persistedAbort=null;
    if(!effCancel&&!activePftId){
     persistedAbort=await syncPersistedAssistantTurn();
    }
    if(turnBox){
     renderCompletedAnswer({
      question:q,
      messageId:(effCancel&&effCancel.message_id)||(persistedAbort&&persistedAbort.id)||null,
      answer:(effCancel&&effCancel.answer_text)||(persistedAbort&&persistedAbort.content)||streamedTextState||'Görev tamamlanmadan durduruldu.',
      meta:(persistedAbort&&persistedAbort.meta)||'İptal edildi',
      providerUsed:(effCancel&&effCancel.provider_used)||(persistedAbort&&persistedAbort.provider_used)||'cancelled',
      sources:(effCancel&&effCancel.citations)||(persistedAbort&&persistedAbort.citations)||latestSourcesState,
      notes:(effCancel&&effCancel.security_notes)||(persistedAbort&&persistedAbort.notes)||[],
      thinking:(effCancel&&effCancel.thinking)||(persistedAbort&&persistedAbort.thinking)||(livePanel&&livePanel.getThinkingText())||'',
      status:(effCancel&&effCancel.status)||(persistedAbort&&persistedAbort.status)||'cancelled',
      coverage:mergeActivityCoverage((effCancel&&effCancel.coverage)||(persistedAbort&&persistedAbort.coverage)),
      warnings:(effCancel&&effCancel.warnings)||(persistedAbort&&persistedAbort.warnings)||['İşlem kullanıcı tarafından durduruldu.'],
      taskId:(effCancel&&effCancel.task_id)||state.activeTaskId,
      createdAt:(persistedAbort&&persistedAbort.created_at)||new Date().toISOString(),
      target:turnBox
     });
    }else{
     ans.textContent='Görev tamamlanmadan durduruldu.';
    }
   }else{
    let persistedErrCatch=null;
    if(turnBox&&activePftId){
     pendingReconnect={taskId:activePftId,host:turnBox,question:q};
    }else{
     await cancelServerActiveWork(state.activeTaskId,state.activeSessionId);
     persistedErrCatch=await syncPersistedAssistantTurn();
    }
    if(turnBox){
     renderCompletedAnswer({
      question:q,
      messageId:(persistedErrCatch&&persistedErrCatch.id)||null,
      answer:(persistedErrCatch&&persistedErrCatch.content)||streamedTextState||('İşlem tamamlanamadı: '+(error&&error.message?error.message:'Bilinmeyen hata')),
      meta:(persistedErrCatch&&persistedErrCatch.meta)||'Bağlantı veya akış hatası',
      providerUsed:(persistedErrCatch&&persistedErrCatch.provider_used)||'stream_error',
      sources:(persistedErrCatch&&persistedErrCatch.citations)||latestSourcesState,
      notes:(persistedErrCatch&&persistedErrCatch.notes)||[],
      thinking:(persistedErrCatch&&persistedErrCatch.thinking)||(livePanel&&livePanel.getThinkingText())||'',
      status:(persistedErrCatch&&persistedErrCatch.status)||'failed',
      coverage:mergeActivityCoverage(persistedErrCatch&&persistedErrCatch.coverage),
      warnings:(persistedErrCatch&&persistedErrCatch.warnings)||[(error&&error.message?error.message:'İstek tamamlanamadı.')],
      taskId:state.activeTaskId,
      createdAt:(persistedErrCatch&&persistedErrCatch.created_at)||new Date().toISOString(),
      target:turnBox
     });
    }else{
     ans.textContent='İşlem tamamlanamadı: '+(error&&error.message?error.message:'Bilinmeyen hata');
    }
   }
   await loadChatSessions().catch(()=>{});
   }
  }finally{
   if(livePanel)livePanel.stop();
   if(cancelBtn){cancelBtn.removeEventListener('click',onCancelClick);cancelBtn.hidden=true;cancelBtn.disabled=false;}
   state.activeAbortController=null;
   resetActiveQueryTracking();
   state.chatBusy=false;
   button.hidden=false;
   updateComposerSubmitState();
   ans.setAttribute('aria-busy','false');
  }
  if(pendingReconnect&&pendingReconnect.taskId&&pendingReconnect.host){
   await recoverOrReconnectPersonTableTask(pendingReconnect.taskId,pendingReconnect.host,pendingReconnect.question);
  }
 }
async function runForm(event,action){event.preventDefault();const button=event.target.querySelector('button[type=submit]');button.disabled=true;try{await action();}catch(error){notice(error.message,true);}finally{button.disabled=false;}}
(()=>{
 document.querySelectorAll('[data-view]').forEach(b=>b.addEventListener('click',()=>show(b.dataset.view)));document.querySelectorAll('[data-go]').forEach(b=>b.addEventListener('click',()=>show(b.dataset.go)));
 $('refresh').addEventListener('click',refresh);
 const queryInput=$('query'),queryForm=$('query-form');
 $('quick-form').addEventListener('submit',e=>{e.preventDefault();const quickQuery=$('quick-query');const q=quickQuery.value.trim();if(!q)return;startNewChat({focus:false});queryInput.value=q;quickQuery.value='';show('research');queryForm.requestSubmit();});
 queryForm.addEventListener('submit',submitQuery);
 const newChatBtn=$('new-chat-btn'),chatFilter=$('chat-filter'),renameChatBtn=$('rename-chat-btn');
 if(newChatBtn)newChatBtn.addEventListener('click',()=>{show('research');startNewChat({focus:true});});
 if(chatFilter)chatFilter.addEventListener('input',renderChatSessionsList);
 if(renameChatBtn)renameChatBtn.addEventListener('click',renameActiveChat);
 $('chat-think-toggle').addEventListener('change',event=>{
  state.chatThinkPreference=event.target.checked;
  try{localStorage.setItem('iz_chat_think',String(state.chatThinkPreference));}catch{}
  updateStudioModelDisplay();
  const pop=$('model-picker-popover');
  if(pop&&!pop.hidden)renderModelPickerPopover();
 });
 $('local-model-select').addEventListener('change',event=>{
  state.modelChoice=event.target.value;
  try{localStorage.setItem('iz_chat_model',state.modelChoice);}catch{}
  syncChatThinkControl();
 });
 const studioModelTrigger=$('studio-model-trigger');
 if(studioModelTrigger)studioModelTrigger.addEventListener('click',e=>{e.stopPropagation();toggleModelPicker();});
 const drawerSearchToggle=$('drawer-search-toggle');
 if(drawerSearchToggle)drawerSearchToggle.addEventListener('click',()=>{
  const wm=$('workspace-menu');
  if(!wm)return;
  const opened=wm.classList.toggle('is-search-open');
  drawerSearchToggle.setAttribute('aria-expanded',String(opened));
  const cf=$('chat-filter');
  if(opened){
   const hist=wm.querySelector('.rail-history');
   if(hist&&!hist.open)hist.open=true;
   if(cf){requestAnimationFrame(()=>{try{cf.focus();}catch{}});}
  }else if(cf&&cf.value){
   cf.value='';
   renderChatSessionsList();
  }
 });
 const openSettingsSheet=()=>{
  closeModelPicker();
  closeAttachPopover();
  closeAllChatSessionMenus();
  const wm=$('workspace-menu');
  if(wm&&wm.open)wm.close();
  if(canAccessArchive()&&typeof loadMailDraftModelPreference==='function'){
   loadMailDraftModelPreference().catch(()=>{});
  }
  const sheet=$('settings-sheet');
  if(sheet&&!sheet.open)sheet.showModal();
 };
 const openSettingsBtn=$('open-settings-sheet-btn'),topbarSettingsBtn=$('topbar-settings-btn');
 const sidebarProfileBtn=$('sidebar-profile-btn'),settingsAccountBtn=$('settings-account-btn'),settingsAdminBtn=$('settings-admin-btn'),settingsAdminOauthBtn=$('settings-admin-oauth-btn'),settingsMailModelBtn=$('settings-mail-model-btn'),settingsVoiceModelsBtn=$('settings-voice-models-btn');
 const openAccountTrigger=()=>{if(isAuthenticatedUser())openProfileDialog();else openAuthDialog();};
 if(openSettingsBtn)openSettingsBtn.addEventListener('click',openSettingsSheet);
 if(topbarSettingsBtn)topbarSettingsBtn.addEventListener('click',openAccountTrigger);
 const settingsSheet=$('settings-sheet'),settingsClose=$('settings-sheet-close'),themeToggleBtn=$('theme-toggle-btn');
 if(settingsClose)settingsClose.addEventListener('click',()=>{if(settingsSheet&&settingsSheet.open)settingsSheet.close();});
 if(settingsSheet)settingsSheet.addEventListener('click',event=>{
  if(event.target===settingsSheet||event.target.closest('[data-view], [data-open-model-manager], #install-app, #settings-account-btn, #settings-admin-btn, #settings-admin-oauth-btn, #settings-mail-model-btn, #settings-voice-models-btn')){
   settingsSheet.close();
  }
 });
 if(sidebarProfileBtn)sidebarProfileBtn.addEventListener('click',openAccountTrigger);
 if(settingsAccountBtn)settingsAccountBtn.addEventListener('click',openAccountTrigger);
 if(settingsAdminBtn)settingsAdminBtn.addEventListener('click',()=>{openAdminDialog('users').catch(()=>{});});
 if(settingsAdminOauthBtn)settingsAdminOauthBtn.addEventListener('click',()=>{openAdminDialog('oauth').catch(()=>{});});
 if(settingsMailModelBtn)settingsMailModelBtn.addEventListener('click',()=>{openModelManager({focusSection:'mail-draft-model'}).catch(()=>{});});
 if(settingsVoiceModelsBtn)settingsVoiceModelsBtn.addEventListener('click',()=>{openModelManager({focusSection:'voice-models'}).catch(()=>{});});
 const inspectionExitBtn=$('chat-inspection-exit-btn');
 if(inspectionExitBtn)inspectionExitBtn.addEventListener('click',async()=>{
  setInspectionMode(null);
  startNewChat({focus:true});
  await loadChatSessions({restoreActive:false}).catch(()=>{});
 });
 const authCloseBtn=$('auth-close-btn'),authForm=$('auth-login-form');
 if(authCloseBtn)authCloseBtn.addEventListener('click',closeAuthDialog);
 if(authForm)authForm.addEventListener('submit',handleAuthLoginSubmit);
 const profileCloseBtn=$('profile-close-btn'),profileOpenAdminBtn=$('profile-open-admin-btn'),profilePwForm=$('profile-password-form'),profileLogoutBtn=$('profile-logout-btn');
 if(profileCloseBtn)profileCloseBtn.addEventListener('click',closeProfileDialog);
 if(profileOpenAdminBtn)profileOpenAdminBtn.addEventListener('click',()=>{openAdminDialog('users').catch(()=>{});});
 if(profilePwForm)profilePwForm.addEventListener('submit',handleProfilePasswordSubmit);
 if(profileLogoutBtn)profileLogoutBtn.addEventListener('click',handleLogoutClick);
 const adminCloseBtn=$('admin-close-btn'),adminTabUsers=$('admin-tab-users-btn'),adminTabChats=$('admin-tab-chats-btn'),adminTabOauth=$('admin-tab-oauth-btn');
 const adminCreateForm=$('admin-create-user-form'),adminUsersRefresh=$('admin-users-refresh-btn');
 const adminChatsSearch=$('admin-chats-search'),adminChatsFilter=$('admin-chats-user-filter'),adminChatsRefresh=$('admin-chats-refresh-btn');
 if(adminCloseBtn)adminCloseBtn.addEventListener('click',()=>{const d=$('admin-dialog');if(d&&d.open)d.close();});
 $('admin-dialog').querySelector('.admin-tabs').addEventListener('keydown',event=>{
  const tabs=Array.from(event.currentTarget.querySelectorAll('[role="tab"]'));
  const index=tabs.indexOf(event.target);
  if(index<0)return;
  const target={
   ArrowLeft:(index+tabs.length-1)%tabs.length,
   ArrowRight:(index+1)%tabs.length,
   Home:0,
   End:tabs.length-1
  }[event.key];
  if(target===undefined)return;
  event.preventDefault();
  tabs[target].click();
  tabs[target].focus();
 });
 if(adminTabUsers)adminTabUsers.addEventListener('click',()=>{switchAdminTab('users');loadAdminUsers().catch(()=>{});});
 if(adminTabChats)adminTabChats.addEventListener('click',()=>{switchAdminTab('chats');loadAdminChats().catch(()=>{});});
 $('admin-tab-feedback-btn').addEventListener('click',()=>{switchAdminTab('feedback');loadAdminFeedback();loadAdminIncidents();});
 $('review-form').addEventListener('submit',async event=>{
  event.preventDefault();
  const button=event.target.querySelector('button');
  button.disabled=true;
  try{await loadIssues({description:$('review-description').value,expected:$('review-expected').value,
   message_id:Number($('review-message').value)||null});}finally{button.disabled=false;}
 });
 $('admin-tab-feedback-btn').addEventListener('click',()=>loadIssues());
 $('admin-tab-development-btn').addEventListener('click',()=>switchAdminTab('development'));
 $('nightly-panel').addEventListener('toggle',()=>{if($('nightly-panel').open)loadNightly();});
 $('nightly-form').addEventListener('submit',async event=>{
  event.preventDefault();
  const values={};
  for(const key of ['mode','model','fallback','effort','hour','attempts','timeout']){
   const input=$('nightly-'+key);
   values[key]=input.type==='number'?input.valueAsNumber:input.value;
  }
  try{await api('/api/admin/nightly',values);$('nightly-result').textContent='Ayarlar kaydedildi.';}
  catch(e){$('nightly-result').textContent=e.message;}
 });
 $('admin-incidents-filter').addEventListener('change',()=>loadAdminIncidents());
 $('admin-incidents-refresh').addEventListener('click',()=>loadAdminIncidents());
 $('admin-incidents-more').addEventListener('click',()=>loadAdminIncidents({more:true}));
 $('admin-feedback-filter').addEventListener('change',()=>loadAdminFeedback());
 $('admin-feedback-refresh').addEventListener('click',()=>loadAdminFeedback());
 $('admin-feedback-more').addEventListener('click',()=>loadAdminFeedback({more:true}));
 $('answer-feedback-close').addEventListener('click',()=>$('answer-feedback-dialog').close());
 $('answer-feedback-dialog').addEventListener('close',()=>{feedbackTarget=null;});
 $('answer-feedback-form').addEventListener('submit',sendAnswerFeedback);
 if(adminTabOauth)adminTabOauth.addEventListener('click',()=>{switchAdminTab('oauth');loadAdminOAuthConfig().catch(err=>setInlineFeedback($('mail-google-admin-feedback'),err.message,'error'));});
 if(adminCreateForm)adminCreateForm.addEventListener('submit',handleAdminCreateUserSubmit);
 if(adminUsersRefresh)adminUsersRefresh.addEventListener('click',()=>{loadAdminUsers().catch(err=>notice(err.message,true));});
 let adminChatSearchTimer=null;
 if(adminChatsSearch)adminChatsSearch.addEventListener('input',()=>{
  if(adminChatSearchTimer)clearTimeout(adminChatSearchTimer);
  adminChatSearchTimer=setTimeout(()=>{loadAdminChats().catch(()=>{});},220);
 });
 if(adminChatsFilter)adminChatsFilter.addEventListener('change',()=>{loadAdminChats().catch(()=>{});});
 if(adminChatsRefresh)adminChatsRefresh.addEventListener('click',()=>{loadAdminChats().catch(err=>notice(err.message,true));});
 if(themeToggleBtn)themeToggleBtn.addEventListener('click',()=>{
  const currentIdx=THEME_ORDER.indexOf(state.uiTheme);
  const next=THEME_ORDER[(currentIdx+1)%THEME_ORDER.length];
  applyUiTheme(next);
  notice('Tema: '+UI_THEMES[next].label);
 });
 const syncComposerBox=()=>{
  queryInput.style.height='auto';
  const nextH=Math.min(180,Math.max(26,queryInput.scrollHeight));
  queryInput.style.height=nextH+'px';
  queryInput.style.overflowY=queryInput.scrollHeight>180?'auto':'hidden';
  updateComposerSubmitState();
 };
 queryInput.addEventListener('input',syncComposerBox);
 queryInput.addEventListener('keydown',e=>{
  if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){
   e.preventDefault();
   const readyAtts=(state.attachedFiles||[]).filter(f=>f.status==='ready'&&f.attachment_id);
   const hasUploading=(state.attachedFiles||[]).some(f=>f.status==='uploading');
   if(!hasUploading&&(queryInput.value.trim()||readyAtts.length>0))queryForm.requestSubmit();
  }
 });
 queryInput.addEventListener('paste',e=>{
  const files=e.clipboardData&&e.clipboardData.files;
  if(files&&files.length){
   e.preventDefault();
   uploadChatFiles(files);
  }
 });
 const attachTrigger=$('composer-attach-trigger'),attachPop=$('composer-attach-popover'),attachFilesBtn=$('attach-files-btn'),chatFileInput=$('chat-file-input');
 if(attachTrigger)attachTrigger.addEventListener('click',e=>{e.stopPropagation();toggleAttachPopover();});
 if(attachFilesBtn&&chatFileInput)attachFilesBtn.addEventListener('click',e=>{e.stopPropagation();closeAttachPopover();chatFileInput.value='';chatFileInput.click();});
 if(chatFileInput)chatFileInput.addEventListener('change',e=>{const files=e.target.files;if(files&&files.length)uploadChatFiles(files);e.target.value='';});
 if(attachPop)attachPop.querySelectorAll('[data-go]').forEach(btn=>btn.addEventListener('click',()=>closeAttachPopover()));
 const researchPanel=document.querySelector('section[data-panel="research"]'),dropOverlay=$('chat-drop-overlay');
 if(researchPanel&&dropOverlay){
  let dragDepth=0;
  const hasDraggedFiles=e=>!(state.activeInspectionSession&&state.activeInspectionSession.is_read_only)&&Boolean(e.dataTransfer&&Array.from(e.dataTransfer.types||[]).includes('Files'));
  const setDropOverlay=visible=>{
   dropOverlay.hidden=!visible;
   researchPanel.classList.toggle('is-drag-over',visible);
  };
  researchPanel.addEventListener('dragenter',e=>{
   if(!hasDraggedFiles(e))return;
   e.preventDefault();
   dragDepth+=1;
   setDropOverlay(true);
  });
  researchPanel.addEventListener('dragover',e=>{
   if(!hasDraggedFiles(e))return;
   e.preventDefault();
   if(e.dataTransfer)e.dataTransfer.dropEffect='copy';
   setDropOverlay(true);
  });
  researchPanel.addEventListener('dragleave',e=>{
   if(!hasDraggedFiles(e))return;
   e.preventDefault();
   dragDepth=Math.max(0,dragDepth-1);
   if(dragDepth===0)setDropOverlay(false);
  });
  researchPanel.addEventListener('drop',e=>{
   if(!hasDraggedFiles(e))return;
   e.preventDefault();
   dragDepth=0;
   setDropOverlay(false);
   if(e.dataTransfer&&e.dataTransfer.files&&e.dataTransfer.files.length){
    uploadChatFiles(e.dataTransfer.files);
   }
  });
  window.addEventListener('dragover',e=>{
   if(document.body.dataset.screen==='research'&&hasDraggedFiles(e))e.preventDefault();
  });
  window.addEventListener('drop',e=>{
   if(document.body.dataset.screen==='research'&&hasDraggedFiles(e)){
    e.preventDefault();
    dragDepth=0;
    setDropOverlay(false);
   }
  });
 }
 syncComposerBox();
 $('doc-filter').addEventListener('input',()=>{state.page=0;renderDocuments();});$('problem-only').addEventListener('change',()=>{state.page=0;renderDocuments();});$('prev-page').addEventListener('click',()=>{state.page--;renderDocuments();});$('next-page').addEventListener('click',()=>{state.page++;renderDocuments();});
 const analysisDoc=$('analysis-doc'),analysisSheet=$('analysis-sheet');
 analysisDoc.addEventListener('change',()=>{analysisSheet.value='';loadAnalyticsTables(analysisDoc.value);});
 analysisSheet.addEventListener('input',updateColumnHints);
 $('scan-form').addEventListener('submit',e=>runForm(e,async()=>{const rawDir=$('scan-path').value.trim(),scanResult=$('scan-result');scanResult.textContent='Arka plan taraması başlatılıyor…';try{const dirs=rawDir?[rawDir]:[];const payload={directories:dirs,run_kind:'initial_scan'};const ocrSel=$('scan-ocr-device'),embSel=$('scan-embedding-device'),pdfSel=$('scan-pdf-backend');if(ocrSel&&ocrSel.value)payload.ocr_device=ocrSel.value;if(embSel&&embSel.value)payload.embedding_device=embSel.value;if(pdfSel&&pdfSel.value)payload.pdf_backend=pdfSel.value;const run=await api('/api/archive/scans',payload);scanResult.textContent=`Tarama kuyruğa alındı (${run.run_kind_label||'İlk tarama'} · ${run.run_id}). İlerleme Arşiv işlemleri ekranında canlı izleniyor.`;show('archive-ops');await refreshArchiveOperations();}catch(error){scanResult.textContent='Tarama başlatılamadı.';throw error;}}));
 const jobsModelSel=$('jobs-model-select'),jobsThinkTgl=$('jobs-think-toggle');
 if(jobsModelSel)jobsModelSel.addEventListener('change',()=>applyJobsModelSettings({model:jobsModelSel.value}));
 if(jobsThinkTgl)jobsThinkTgl.addEventListener('change',()=>applyJobsModelSettings({thinkEnabled:jobsThinkTgl.checked}));
 document.querySelectorAll('[data-open-model-manager]').forEach(b=>b.addEventListener('click',()=>{closeModelPicker();openModelManager({focusSection:b.dataset.modelSection});}));
 $('shared-model-form').addEventListener('submit',connectSharedModel);
 $('model-manager-settings-view').addEventListener('click',()=>openModelManager());
 $('model-manager-sharing-view').addEventListener('click',()=>openModelManager({focusSection:'shared-models'}));
 $('model-manager-dialog').addEventListener('close',()=>{
  if($('model-manager-dialog').open)return;
  localShareVisit++;
  clearTimeout(localShareTimer);
 });
 $('local-share-form').addEventListener('submit',event=>{
  event.preventDefault();
  const model=$('local-share-model').value;
  if(model)changeLocalSharing(model);
 });
 $('local-share-stop').addEventListener('click',()=>changeLocalSharing());
 $('local-share-refresh').addEventListener('click',()=>refreshLocalSharing(true));
 $('local-share-copy').addEventListener('click',copyLocalShareCode);
 $('shared-model-refresh').addEventListener('click',()=>refreshSharedModels().catch(showSharedModelError));
 const modelMgrClose=$('model-manager-close');
 $('external-cloud-provider').addEventListener('change',syncExternalCloudProvider);
 $('external-cloud-form').addEventListener('submit',saveExternalCloudSettings);
 $('external-cloud-test').addEventListener('click',testExternalCloud);
 $('external-cloud-clear').addEventListener('click',clearExternalCloudKey);
 const cloudForm=$('cloud-settings-form'),cloudClearKey=$('cloud-clear-key-btn'),cloudTestBtn=$('cloud-test-btn');
 if(modelMgrClose)modelMgrClose.addEventListener('click',closeModelManager);
 const composerMicBtn=$('voice-mic-btn');
 if(composerMicBtn)composerMicBtn.addEventListener('click',()=>{
  const qEl=$('query');
  if(qEl&&typeof toggleVoiceDictationForTarget==='function'){
   toggleVoiceDictationForTarget(qEl,{button:composerMicBtn,statusBox:$('voice-mic-status'),statusText:$('voice-mic-status-text')});
  }
 });
 if(cloudForm)cloudForm.addEventListener('submit',handleCloudSettingsSubmit);
 if(cloudClearKey)cloudClearKey.addEventListener('click',handleCloudClearKey);
 if(cloudTestBtn)cloudTestBtn.addEventListener('click',handleCloudTestConnection);
 document.querySelectorAll('[data-job]').forEach(b=>b.addEventListener('click',async()=>{
  const action=b.dataset.job;
  b.disabled=true;
  if(action==='stop'){
   b.textContent='Durduruluyor…';
   const jobStateEl=$('job-state');
   if(jobStateEl){jobStateEl.textContent='DURDURULUYOR';jobStateEl.className='tag is-paused';}
  }
  try{
   const payload=action==='start'?{model:(jobsModelSel&&jobsModelSel.value)||undefined,think_enabled:jobsThinkTgl?Boolean(jobsThinkTgl.checked):undefined}:{};
   const result=await api('/api/jobs/'+action,payload);
   notice(result.message||'İşlem tamamlandı.');
   await refreshJobs();
  }catch(error){
   notice(error.message,true);
   await refreshJobs().catch(()=>{b.disabled=false;});
  }
 }));
 document.querySelectorAll('[data-doc-filter]').forEach(btn=>btn.addEventListener('click',()=>{
  jobsState.docFilter=btn.dataset.docFilter||'all';
  document.querySelectorAll('[data-doc-filter]').forEach(x=>x.classList.toggle('is-active',x===btn));
  stopLiveProgressStream();
  syncLiveProgressScope();
  refreshJobs().catch(()=>{});
 }));
 $('analytics-form').addEventListener('submit',e=>runForm(e,async()=>{const data=await api('/api/analytics/calculate',{doc_id:Number(analysisDoc.value),target_column:$('analysis-column').value.trim(),sheet_name:analysisSheet.value.trim()||null,operation:$('analysis-operation').value});$('analysis-result').textContent=`Sonuç: ${number(data.result_value)} ${data.currency_or_unit||''}\nKatkı veren kayıt: ${number(data.row_count)}\n\n`+(data.contributing_cells||[]).map(c=>`${c.file_name} · ${c.sheet_name}!${c.cell_address}: ${c.raw_value}`).join('\n');}));
 $('pii-form').addEventListener('submit',e=>runForm(e,async()=>{const data=await api('/api/security/mask-pii',{text:$('pii-text').value});$('pii-result').textContent=data.masked_text;}));
 const orgProfileForm=$('org-profile-form'),orgProfileCancelBtn=$('org-profile-cancel-btn');
 if(orgProfileForm)orgProfileForm.addEventListener('submit',e=>runForm(e,async()=>{const orgIdEl=$('org-profile-id');const editId=(orgIdEl&&orgIdEl.value||'').trim();const body={legal_name:$('org-legal-name').value.trim(),address:$('org-address').value.trim(),signatory_name:$('org-signatory-name').value.trim(),signatory_title:$('org-signatory-title').value.trim(),require_tc_kimlik:Boolean($('org-require-tc').checked),is_default:Boolean($('org-is-default').checked)};if(editId){await api(`/api/org-profiles/${encodeURIComponent(editId)}`,body,'PUT');notice('Kurum profili güncellendi.');}else{await api('/api/org-profiles',body,'POST');notice('Kurum profili kaydedildi.');}resetOrgProfileForm();await loadOrgProfiles();}));
 if(orgProfileCancelBtn)orgProfileCancelBtn.addEventListener('click',resetOrgProfileForm);
 const backupManifestEl=$('backup-manifest-path'),backupResultEl=$('backup-result'),backupVerifyForm=$('backup-verify-form');
 $('backup-form').addEventListener('submit',e=>runForm(e,async()=>{const bdir=$('backup-path').value.trim();const data=await api('/api/backup/create',{backup_dir:bdir});backupResultEl.textContent=`Yedek oluşturuldu: ${data.snapshot_id}\nBelge: ${number(data.total_documents)} · Parça: ${number(data.total_chunks)} · İlişki: ${number(data.total_relations)}`;if(backupManifestEl)backupManifestEl.value=bdir.replace(/[\\/]+$/,'')+'/'+data.snapshot_id+'/manifest.json';}));
 if(backupVerifyForm)backupVerifyForm.addEventListener('submit',e=>runForm(e,async()=>{const mpath=backupManifestEl.value.trim();const data=await api('/api/backup/verify',{manifest_path:mpath});backupResultEl.textContent=`Doğrulama: ${data.valid?'GEÇERLİ':'GEÇERSİZ'}\n${data.message||''}`;}));
})();

 const opsState={timerId:null,inFlight:false,queuedRefresh:false,wasActive:false,lastSuccessAt:null,lastErrorCount:0};
const opsStageLabels={
 discovery:'Klasör keşfi',
 queuing:'Dosyalar kuyruğa ekleniyor',
 queued:'Kuyrukta bekliyor',
 stability_wait:'Kararlılık bekleniyor',
 inspecting:'Dosya inceleniyor',
 hash_check:'İçerik özeti kontrolü',
 extract:'Metin ve tablolar çıkarılıyor',
 parsing:'Metin çıkarılıyor',
 embed:'Embedding vektörleri hesaplanıyor',
 sqlite_commit:'Katalog / FTS5 yazılıyor',
 catalog_fts:'Katalog / FTS5 yazılıyor',
 qdrant_sync:'Qdrant vektör deposuna yazılıyor',
 embedding_vector:'Vektör hesaplama / Qdrant yazımı',
 activation_pending:'Etkinleştirme bekleniyor',
 deep_enqueue:'Derin analiz kuyruğuna alınıyor',
 deep_analysis_queued:'Derin analiz kuyruğuna alındı',
 done:'Tamamlandı',
 completed:'Tamamlandı',
 unchanged:'Değişmedi',
 skipped:'Atlandı',
 failed:'Hatalı',
 error:'Hata',
 retry_wait:'Yeniden deneme bekliyor',
 interrupted:'Kesildi',
 stopped:'Durduruldu',
 stopping:'Durduruluyor',
 paused:'Duraklatıldı',
 pausing:'Duraklatılıyor',
 partial_access:'Kısmi erişim / Eksik tarama',
 recovered:'Yeniden başlatmadan sürdürülüyor'
};
const opsRunStatusLabels={
 discovering:'Keşif sürüyor',
 running:'İşleniyor',
 pausing:'Duraklatılıyor',
 paused:'Duraklatıldı',
 completed:'Tamamlandı',
 completed_with_errors:'Hatalarla tamamlandı',
 interrupted:'Kesildi / Kurtarma gerekli',
 failed:'Başarısız'
};
function scheduleArchiveOpsPoll(delayMs){
 if(opsState.timerId){clearTimeout(opsState.timerId);opsState.timerId=null;}
 if(document.hidden||liveStreamState.connected||!canAccessArchive()||document.body.dataset.screen!=='archive-ops')return;
 opsState.timerId=setTimeout(()=>{
  if(!document.hidden&&!liveStreamState.connected&&canAccessArchive()){
   const screen=document.body.dataset.screen;
   if(screen==='archive-ops'||opsState.wasActive){
    refreshArchiveOperations().catch(()=>{});
   }else{
    scheduleArchiveOpsPoll(6000);
   }
  }
 },delayMs);
}
function archiveScheduleText(worker){
 if(worker?.daytime_throttle){
  if(worker.pause_reason==='manual')return 'Elle duraklatıldı.';
  if(worker.waiting_for_search)return 'Arşiv aramasına öncelik veriliyor.';
  return worker.indexing_mode==='low'
   ? 'İndeksleme düşük hızda · 22.00’de tam hıza geçer.'
   : 'İndeksleme tam hızda · Pazar 24 saat tam hız.';
 }
 if(worker?.indexing_window_open!==false)return '';
 return worker.pause_reason==='manual'
  ? 'Elle duraklatıldı · İndeksleme saatleri 22.00–08.00, pazar 24 saat.'
  : 'Çalışma saatleri dışında · Arşiv indeksleme 22.00’de devam eder.';
}
function renderArchiveLiveCard(data){
 const card=$('archive-live-card');
 if(!card)return;
 const worker=data?.worker||{};
 const activeRun=(data&&(data.active_run||(data.focus_run&&['discovering','running'].includes(String(data.focus_run.status||''))?data.focus_run:null)))||null;
 const pausedRun=(data&&(data.paused_run||(data.focus_run&&String(data.focus_run.status||'')==='paused'?data.focus_run:null)))||null;
 const isPausing=Boolean(worker.pause_requested||worker.status==='pausing');
 const isPaused=Boolean((worker.is_paused||worker.status==='paused'||pausedRun)&&!activeRun&&!isPausing);
 const sources=Array.isArray(data?.sources)?data.sources:[];
 const hasQueued=!isPaused&&(data?.has_queued||sources.some(s=>Number(s.pending_count||0)>0||Number(s.processing_count||0)>0));
 const isRunning=Boolean(activeRun)||hasQueued;
 const run=activeRun||pausedRun||null;
 if(!run||(!isRunning&&!isPaused)){
  card.hidden=true;
  return;
 }
 card.hidden=false;
 const titleEl=$('archive-live-title'),badgeEl=$('archive-live-badge'),metaEl=$('archive-live-meta');
 const fileLbl=$('archive-live-file-label'),pctEl=$('archive-live-pct'),bar=$('archive-live-progress');
 const vecWrap=$('archive-live-vec-wrap'),vecLbl=$('archive-live-vec-label'),vecPct=$('archive-live-vec-pct'),vecBar=$('archive-live-vec-progress');
 const inflightEl=$('archive-live-inflight');
 const pauseBtn=$('archive-live-pause-btn'),resumeBtn=$('archive-live-resume-btn');
 const rKind=run.run_kind_label||run.run_kind||'Tarama';
 const isWaiting=!isPaused&&!isPausing&&run.queue_state==='waiting';
 if(titleEl)titleEl.textContent=rKind;
 if(badgeEl){
  badgeEl.textContent=isPausing?'DURAKLATILIYOR':(isPaused?'DURAKLATILDI':(isWaiting?'SIRADA':'CANLI'));
  badgeEl.className='tag '+((isPausing||isPaused)?'is-paused':'is-active');
 }
 if(pauseBtn){
  pauseBtn.hidden=!(isRunning&&!isPaused);
  pauseBtn.disabled=isPausing;
 }
 if(resumeBtn){
  resumeBtn.hidden=!isPaused;
  resumeBtn.disabled=worker.indexing_window_open===false&&worker.pause_reason!=='manual';
 }
 const elPart=run.elapsed_seconds!=null?`Geçen süre: ${formatDurationTr(run.elapsed_seconds)}`:'';
 const etaPart=isPaused?'':(run.eta_measured&&run.eta_seconds!=null?`Kalan: ${formatDurationTr(run.eta_seconds)}`:(run.eta_note||'Ölçülüyor'));
 const spdLabel=formatScanSpeedTr(run.speed_files_per_sec);
 const spdPart=!isPaused&&spdLabel?`Hız: ${spdLabel}`:'';
 if(metaEl)metaEl.textContent=[archiveScheduleText(worker),elPart,spdPart,isWaiting?'':etaPart].filter(Boolean).join(' · ');
 renderScanTelemetryBar($('archive-live-telemetry'),run,{isPaused,isDiscovering:!run.discovery_complete});
 const breakdown=$('archive-live-breakdown');
 breakdown.hidden=!run.discovery_complete;
 if(!run.discovery_complete){
  if(bar){
   if(isPaused){bar.value=0;}else{bar.removeAttribute('value');}
  }
  if(fileLbl)fileLbl.textContent=isPaused?`Klasör keşfi duraklatıldı · ${number(run.discovered_files||0)} dosya bulundu`:`Klasörler taranıyor · ${number(run.discovered_files||0)} dosya bulundu`;
  if(pctEl)pctEl.textContent=isPaused?'Duraklatıldı':'Keşfediliyor…';
  }else{
   const pct=Number(run.completion_percent||0);
   const readyCnt=Number(run.succeeded_files||0)+Number(run.unchanged_files||0);
   const skipCnt=Number(run.skipped_files||0),failCnt=Number(run.failed_files||0);
   if(bar)bar.value=pct;
   if(fileLbl)fileLbl.textContent=number(run.processed_files||0)+' / '+number(run.total_files||0)+' dosya incelendi';
   breakdown.textContent=number(readyCnt)+' hazır · '+number(skipCnt)+' atlanan · '+number(failCnt)+' hatalı';
   if(pctEl)pctEl.textContent='%'+number(pct);
  }
  const cExp=Number(run.chunks_expected||0),cWr=Number(run.chunks_written||0);
  if(vecWrap){
   if(!isPaused&&(cExp>0||['embed','qdrant_sync','embedding_vector'].includes(String(run.current_stage||'')))){
    vecWrap.hidden=false;
    const vPct=cExp>0?Math.min(100,Math.round((cWr/cExp)*1000)/10):0;
    if(vecLbl)vecLbl.textContent=`İncelenen dosyaların vektörleri ${number(cWr)}/${number(cExp)} parça`;
    if(vecPct)vecPct.textContent=`%${vPct}`;
    if(vecBar)vecBar.value=vPct;
   }else{vecWrap.hidden=true;}
  }
  if(inflightEl){
   if(isPausing){
    inflightEl.textContent=run.current_file?`Duraklatılıyor (${run.current_file})… Güvenli noktada bekletilecek.`:'Arşiv işlemi güvenli noktada duraklatılıyor…';
   }else if(isPaused){
    inflightEl.textContent='Tarama kaldığı yerden devam eder. Bu sırada arşivde araştırma yapabilirsiniz.';
   }else if(isWaiting){
    inflightEl.textContent=`Bu çalışma sırada. Genel kuyrukta ${number(data.queue_count||0)} dosya var.`;
   }else{
    inflightEl.textContent=run.current_file?`Şu an: ${run.current_file} · Aşama: ${opsStageLabels[run.current_stage]||run.current_stage||'—'}`:'Kuyruk işleniyor…';
   }
  }
 }
 function renderArchiveOperations(data){
  liveBannerState.opsData=data;
  renderLiveActivityBanner();
  renderArchiveLiveCard(data);
  const worker=data.worker||{};
  const subs=data.subsystems||{};
  const badge=$('ops-worker-state'),schedule=$('ops-indexing-schedule');
  if(schedule){
   schedule.hidden=!worker.indexing_schedule;
   schedule.textContent=archiveScheduleText(worker)||'İndeksleme 22.00–08.00 · Pazar 24 saat · Türkiye saati';
  }
   if(badge){
    if(worker.lock_conflict){
     badge.textContent='Kilit çakışması';
     badge.className='tag warn';
    }else if(worker.status==='stopping'){
     badge.textContent='Durduruluyor';
     badge.className='tag warn';
    }else if(worker.pause_requested||worker.status==='pausing'){
     badge.textContent='Duraklatılıyor';
     badge.className='tag is-paused';
    }else if(worker.is_paused||worker.status==='paused'){
     badge.textContent=worker.indexing_window_open===false&&worker.pause_reason!=='manual'?'Zamanlama bekleniyor':'Duraklatıldı';
     badge.className='tag is-paused';
    }else if(worker.is_running){
     badge.textContent='Otomatik izleme etkin';
     badge.className='tag ok';
    }else{
     badge.textContent='İzleyici beklemede';
     badge.className='tag';
    }
   }
   const sourcesAll=Array.isArray(data.sources)?data.sources:[];
   const isWorkerPausing=Boolean(worker.pause_requested||worker.status==='pausing');
   const hasPausedState=Boolean(data.paused_run||worker.is_paused||worker.status==='paused');
   const isWorkerPaused=Boolean(hasPausedState&&!data.active_run&&!isWorkerPausing);
   const hasQueuedRun=!isWorkerPaused&&sourcesAll.some(s=>Number(s.pending_count||0)>0||Number(s.processing_count||0)>0);
   const hasActiveOps=Boolean(data.active_run)||hasQueuedRun;
   const opsPauseBtn=$('ops-pause-btn'),opsResumeBtn=$('ops-resume-btn');
   if(opsPauseBtn){
    opsPauseBtn.hidden=!(hasActiveOps&&!isWorkerPaused);
    opsPauseBtn.disabled=isWorkerPausing;
   }
   if(opsResumeBtn){
    opsResumeBtn.hidden=!isWorkerPaused;
    opsResumeBtn.disabled=worker.indexing_window_open===false&&worker.pause_reason!=='manual';
   }
   const cat=subs.catalog_fts||{};
   const opsSubCatStatus=$('ops-sub-catalog-status'),opsSubCatDetail=$('ops-sub-catalog-detail');
   if(opsSubCatStatus)opsSubCatStatus.textContent=cat.status_label||'—';
   if(opsSubCatDetail)opsSubCatDetail.textContent=`Toplam kayıtlı: ${number(cat.total_documents)} belge · ${number(cat.total_chunks)} metin parçası · ${number(cat.total_cells)} tablo hücresi`;
   const vec=subs.vector_qdrant||{};
   const opsSubVecStatus=$('ops-sub-vector-status'),opsSubVecDetail=$('ops-sub-vector-detail');
   if(opsSubVecStatus)opsSubVecStatus.textContent=vec.status_label||'—';
   if(opsSubVecDetail){
    const vc=vec.counts||{};
    opsSubVecDetail.textContent=`Profil: ${vec.expected_model||'—'} · Qdrant nokta: ${number(vec.qdrant_points)} · Eşitlenen: ${number(vc.synced)}/${number(vec.indexable_docs)} · Etkinleş. bekleyen: ${number(vc.activation_pending)} · Ölçülmemiş: ${number(vc.unmeasured)} · Hatalı/Kısmi: ${number((vc.failed||0)+(vc.partial||0))}`;
   }
   const deep=subs.deep_analysis||{};
   const opsSubDeepStatus=$('ops-sub-deep-status'),opsSubDeepDetail=$('ops-sub-deep-detail');
   if(opsSubDeepStatus)opsSubDeepStatus.textContent=deep.status_label||'—';
   if(opsSubDeepDetail)opsSubDeepDetail.textContent=`Model: ${deep.deep_model||'—'} · Bekleyen: ${number(deep.pending_count)} · Tamamlanan: ${number(deep.completed_count)} · Hatalı: ${number(deep.failed_count)}`;

   const run=data.focus_run||null;
   const runTitle=$('ops-run-title'),runSub=$('ops-run-subtitle');
   const fileLbl=$('ops-run-file-label'),pctLbl=$('ops-run-pct-label'),prog=$('ops-run-progress');
   const vecWrap=$('ops-vec-progress-wrap'),vecLbl=$('ops-vec-progress-label'),vecPct=$('ops-vec-progress-pct'),vecProg=$('ops-vec-progress');
   const counters=$('ops-run-counters'),inflightEl=$('ops-run-inflight');
   const progressWrap=$('ops-run-progress-wrap'),readyLabel=$('ops-run-ready-label');
   progressWrap.hidden=!run;
   readyLabel.hidden=!run?.discovery_complete;
   if(!run){
    renderScanTelemetryBar($('ops-run-telemetry'),null);
    if(runTitle)runTitle.textContent='Tarama durumu';
    if(runSub)runSub.textContent='Henüz kayıtlı tarama veya otomatik güncelleme çalışması yok.';
    if(prog){prog.value=0;}
    if(fileLbl)fileLbl.textContent='Dosya ilerlemesi';
    if(pctLbl)pctLbl.textContent='—';
    if(vecWrap)vecWrap.hidden=true;
    if(counters)counters.replaceChildren();
    if(inflightEl)inflightEl.textContent=isWorkerPaused?'Arşiv işlemleri duraklatıldı. Devam ettirebilir veya bu sırada kaynak araştırması yapabilirsiniz.':'Etkin dosya yok.';
   }else{
    const runIsPaused=Boolean(run.status==='paused'||(isWorkerPaused&&!['completed','completed_with_errors','failed','interrupted'].includes(String(run.status||''))));
    const rKind=run.run_kind_label||run.run_kind||'Tarama';
    const runIsWaiting=!runIsPaused&&!isWorkerPausing&&run.queue_state==='waiting';
    const rStat=isWorkerPausing&&!runIsPaused?'Duraklatılıyor':(runIsWaiting?'Sırada bekliyor':(opsRunStatusLabels[run.status]||run.status||'—'));
    if(runTitle)runTitle.textContent=badge?.textContent===rStat?rKind:`${rKind} · ${rStat}`;
    const elapsedPart=run.elapsed_seconds!=null?` · Geçen süre: ${formatDurationTr(run.elapsed_seconds)}`:'';
    const etaPart=runIsPaused||runIsWaiting?'':(run.eta_measured&&run.eta_seconds!=null?`Tahmini kalan süre: ${formatDurationTr(run.eta_seconds)}`:(run.eta_note||'Henüz ölçülmedi'));
    const spdLabel=formatScanSpeedTr(run.speed_files_per_sec);
    const speedPart=!runIsPaused&&spdLabel?` · Hız: ${spdLabel}`:'';
    const latePart=run.late_added_files?` · Tarama sırasında yeni eklenen: ${number(run.late_added_files)}`:'';
    if(runSub)runSub.textContent=`Başlangıç: ${formatShortTime(run.started_at)||'—'}${elapsedPart}${etaPart?' · '+etaPart:''}${speedPart}${latePart}`;
    renderScanTelemetryBar($('ops-run-telemetry'),run,{isPaused:runIsPaused,isDiscovering:!run.discovery_complete});
    if(!run.discovery_complete){
     if(prog){
      if(runIsPaused){prog.value=0;}else{prog.removeAttribute('value');}
     }
     if(fileLbl)fileLbl.textContent=runIsPaused?`Klasör keşfi duraklatıldı · ${number(run.discovered_files)} dosya bulundu`:`Klasörler taranıyor · ${number(run.discovered_files)} dosya bulundu`;
     if(pctLbl)pctLbl.textContent=runIsPaused?'Duraklatıldı':'Keşif sürüyor…';
    }else{
     if(prog)prog.value=Number(run.completion_percent||0);
     if(fileLbl)fileLbl.textContent=`${number(run.processed_files)} / ${number(run.total_files)} dosya incelendi`;
     const procSucc=run.processed_success_percent!=null?run.processed_success_percent:run.success_percent;
     if(pctLbl)pctLbl.textContent='%'+number(run.completion_percent||0);
     readyLabel.textContent='Tüm dosyalarda hazır: %'+number(run.success_percent||0)+' · İncelenen dosyalarda hazır: %'+number(procSucc||0);
    }
    const cExp=Number(run.chunks_expected||0),cWr=Number(run.chunks_written||0);
    if(vecWrap){
     if(!runIsPaused&&(cExp>0||['embed','qdrant_sync','embedding_vector'].includes(String(run.current_stage||'')))){
      vecWrap.hidden=false;
      const vPct=cExp>0?Math.min(100,Math.round((cWr/cExp)*1000)/10):0;
      if(vecLbl)vecLbl.textContent=`İncelenen dosyaların vektörleri ${number(cWr)}/${number(cExp)} parça`;
      if(vecPct)vecPct.textContent=`${vPct}%`;
      if(vecProg)vecProg.value=vPct;
     }else{
      vecWrap.hidden=true;
     }
    }
    if(counters){
     counters.replaceChildren();
     for(const [lbl,val] of [
      ['Başarılı',run.succeeded_files],
      ['Değişmedi',run.unchanged_files],
      ['Atlanan',run.skipped_files],
      ['Hatalı',run.failed_files],
      ['Tekrar sırada',run.retry_pending_files]
     ]){
      const box=document.createElement('div');box.className='job-stat';box.textContent=lbl;
      const st=document.createElement('strong');st.textContent=number(val||0);box.append(st);
      counters.append(box);
     }
    }
    if(inflightEl){
     if(isWorkerPausing&&!runIsPaused){
      inflightEl.textContent=run.current_file?`Duraklatılıyor (${run.current_file})… Güvenli noktada duraklatılacak.`:'Arşiv işlemi güvenli noktada duraklatılıyor…';
     }else if(runIsPaused){
      inflightEl.textContent='Tarama kaldığı yerden devam eder. Bu sırada arşivde araştırma yapabilirsiniz.';
     }else if(runIsWaiting){
      inflightEl.textContent=`Bu çalışma sırada. Genel kuyrukta ${number(data.queue_count||0)} dosya var.`;
     }else if(run.current_file){
      inflightEl.textContent=`Şu an: ${run.current_file} · Aşama: ${opsStageLabels[run.current_stage]||run.current_stage||'—'}`;
     }else if(run.error_message){
      inflightEl.textContent=run.error_message;
     }else{
      inflightEl.textContent=run.status==='completed'?'Çalışma tamamlandı.':(run.status==='completed_with_errors'?(run.current_stage==='partial_access'?'Kısmi erişim nedeniyle tarama eksik tamamlandı; erişilemeyen kapsamdaki önceki kayıtlar korundu.':(run.current_stage==='activation_pending'?'Yeni vektör sürümü için Qdrant etkinleştirmesi bekleniyor; arka planda otomatik yeniden denenecek.':'Bazı dosyalarda veya klasörlerde hata oluştu.')):'Etkin dosya yok.');
     }
    }
   }

   const recent=Array.isArray(data.recent_runs)?data.recent_runs:[];
   const opsRecentCount=$('ops-recent-runs-count'),opsRecentRuns=$('ops-recent-runs');
   if(opsRecentCount)opsRecentCount.textContent=String(recent.length);
   if(opsRecentRuns){
    opsRecentRuns.replaceChildren();
    if(!recent.length){
     const p=document.createElement('p');p.className='muted small';p.textContent='Kayıtlı çalışma geçmişi yok.';opsRecentRuns.append(p);
    }else{
     recent.forEach(rr=>{
      const row=document.createElement('div');row.className='ops-recent-row';
      const left=document.createElement('strong');left.textContent=`${rr.run_kind_label||rr.run_kind} (${opsRunStatusLabels[rr.status]||rr.status})`;
      const mid=document.createElement('span');mid.className='muted small';const rrProcSucc=rr.processed_success_percent!=null?rr.processed_success_percent:rr.success_percent;mid.textContent=`${formatShortTime(rr.started_at)} · ${number(rr.processed_files)}/${number(rr.total_files)} dosya · Tamamlama %${rr.completion_percent||0} · Hazır %${rr.success_percent||0} (İşl. %${rrProcSucc||0})`;
      row.append(left,mid);
      opsRecentRuns.append(row);
     });
    }
   }

  const srcBody=$('ops-sources-body');
  if(srcBody){
   srcBody.replaceChildren();
   const sources=Array.isArray(data.sources)?data.sources:[];
   if(!sources.length){
    const tr=document.createElement('tr');const td=cell('Henüz yapılandırılmış arşiv kaynağı yok.');td.colSpan=6;tr.append(td);srcBody.append(tr);
   }else{
    sources.forEach(s=>{
     const tr=document.createElement('tr');
     const pathTd=cell('');
     const title=document.createElement('strong');title.textContent=s.name||s.source_id;
     const pathSmall=document.createElement('small');pathSmall.className='muted';pathSmall.textContent=s.root_path+(s.read_only?' · Salt okunur':'');
     pathTd.append(title,document.createElement('br'),pathSmall);

     const watchModeText=s.watch_mode==='read_directory_changes'?'Windows Anlık İzleme':(s.watch_mode==='polling'?'Yoklama (Polling)':(s.watch_mode||'—'));
     const statusText=s.status==='online'?'Çevrimiçi':(s.status==='partial'?'Kısmi erişim':(s.status==='offline'?'Çevrimdışı':'Hatalı'));
    const connTd=cell(`${statusText} · ${watchModeText}`);
    const maxDet=document.createElement('small');maxDet.className='muted';
    maxDet.textContent=`Azami algılama: ${s.max_detection_interval_sec!=null?s.max_detection_interval_sec+' sn':'—'}`;
    connTd.append(document.createElement('br'),maxDet);
    if(s.last_error){
     const errS=document.createElement('small');errS.className='muted';errS.textContent=s.last_error;connTd.append(document.createElement('br'),errS);
    }

    const scanTd=cell(s.last_success_scan_at?formatShortTime(s.last_success_scan_at):'Henüz yok');
    const inflightTxt=s.in_flight_file?`${s.in_flight_file} (${opsStageLabels[s.in_flight_stage]||s.in_flight_stage||'işleniyor'})`:'Yok';
    const queueTd=cell(`Şu an: ${inflightTxt}`);
    const qSub=document.createElement('small');qSub.className='muted';
    qSub.textContent=`Bekleyen: ${number(s.pending_count)} · Tekrar sırada: ${number(s.retry_queued_count)}`;
    queueTd.append(document.createElement('br'),qSub);

    const resTd=cell(`Başarılı: ${number(s.succeeded_count)} · Değişmedi: ${number(s.unchanged_count)}`);
    const resSub=document.createElement('small');resSub.className='muted';
    resSub.textContent=`Atlanan: ${number(s.skipped_count)} · Hatalı: ${number(s.failed_count)}`;
    resTd.append(document.createElement('br'),resSub);

    const actTd=cell('');
    const recBtn=document.createElement('button');recBtn.type='button';recBtn.className='text-button';recBtn.textContent='Eşitle';
    recBtn.addEventListener('click',async()=>{recBtn.disabled=true;try{await api(`/api/archive/sources/${encodeURIComponent(s.source_id)}/reconcile`,{});notice('Kaynak eşitlendi.');await refreshArchiveOperations();}catch(err){notice(err.message,true);}finally{recBtn.disabled=false;}});
    actTd.append(recBtn);
    tr.append(pathTd,connTd,scanTd,queueTd,resTd,actTd);
    srcBody.append(tr);
   });
  }
 }

 const qBody=$('ops-queue-body');
 if(qBody){
  qBody.replaceChildren();
  const items=Array.isArray(data.queue_items)?data.queue_items:[];
  if(!items.length){
   const tr=document.createElement('tr');const td=cell('Kuyrukta bekleyen veya hatalı dosya yok.');td.colSpan=4;tr.append(td);qBody.append(tr);
  }else{
   items.forEach(item=>{
    const tr=document.createElement('tr');
    const fTd=cell('');
    const fn=document.createElement('strong');fn.textContent=item.file_name||item.file_path;
    const fp=document.createElement('small');fp.className='muted';fp.textContent=item.file_path;
    fTd.append(fn,document.createElement('br'),fp);

    const stLabel=opsStageLabels[item.stage]||item.stage||item.status;
    const vecPart=Number(item.chunks_expected||0)>0?` · vektör yazımı ${number(item.chunks_written||0)}/${number(item.chunks_expected)} parça`:'';
    const stTd=cell(`${stLabel}${vecPart}`);
    const att=document.createElement('small');att.className='muted';att.textContent=`Durum: ${item.status} · Deneme: ${number(item.attempt_count||0)}`;
    stTd.append(document.createElement('br'),att);

    const whyTd=cell(item.wait_reason||item.last_error||'—');
    if(item.last_error&&item.wait_reason&&item.last_error!==item.wait_reason){
     const errD=document.createElement('small');errD.className='muted';errD.textContent=item.last_error;
     whyTd.append(document.createElement('br'),errD);
    }

    const actTd=cell('');
    if(item.can_retry){
     const rBtn=document.createElement('button');rBtn.type='button';rBtn.className='button secondary small-cta';rBtn.textContent='Tekrar dene';
     rBtn.addEventListener('click',async()=>{rBtn.disabled=true;try{await api(`/api/archive/queue/${encodeURIComponent(item.id)}/retry`,{});notice(`Tekrar deneme sırasına alındı: ${item.file_name}`);await refreshArchiveOperations();}catch(err){notice(err.message,true);rBtn.disabled=false;}});
     actTd.append(rBtn);
    }else{
     actTd.textContent='—';
    }
    tr.append(fTd,stTd,whyTd,actTd);
    qBody.append(tr);
   });
  }
 }
}
async function refreshArchiveOperations(signal){
 if(opsState.inFlight){
  opsState.queuedRefresh=true;
  return null;
 }
 opsState.inFlight=true;
 const metaEl=$('ops-refresh-meta');
 try{
  const data=await api('/api/archive/operations',undefined,undefined,{signal});
  renderArchiveOperations(data);
  opsState.lastErrorCount=0;
  opsState.lastSuccessAt=data.generated_at||new Date().toISOString();
  if(metaEl){
   metaEl.textContent=`Son başarılı ölçüm: ${formatShortTime(opsState.lastSuccessAt)||'az önce'}`;
   metaEl.title=opsState.lastSuccessAt;
  }
  const worker=data.worker||{};
  const isPaused=Boolean((worker.is_paused||worker.status==='paused'||data.paused_run)&&!data.active_run&&!worker.pause_requested);
  const sources=Array.isArray(data.sources)?data.sources:[];
  const hasQueued=!isPaused&&sources.some(s=>Number(s.pending_count||0)>0||Number(s.processing_count||0)>0);
  const hasActivationPending=Number(data.subsystems?.vector_qdrant?.counts?.activation_pending||0)>0;
  const nowActive=Boolean(data.active_run)||hasQueued||hasActivationPending;
  if(opsState.wasActive&&!nowActive){
   refresh().catch(()=>{});
  }
  opsState.wasActive=nowActive;
  scheduleArchiveOpsPoll(nowActive?1500:5000);
  return data;
 }catch(err){
  opsState.lastErrorCount+=1;
  if(metaEl){
   const lastLabel=opsState.lastSuccessAt?`Son başarılı ölçüm: ${formatShortTime(opsState.lastSuccessAt)} · `:'';
   metaEl.textContent=`${lastLabel}Geçici yenileme hatası (tekrar denenecek)`;
   metaEl.title=(err&&err.message)||'Arşiv durumu geçici olarak alınamadı.';
  }
  if(document.body.dataset.screen==='archive-ops'&&opsState.lastErrorCount===1){
   notice(`Arşiv durumu yenilenemedi; son geçerli ölçüm korunuyor: ${(err&&err.message)||'bağlantı hatası'}`,true);
  }
  scheduleArchiveOpsPoll(Math.min(15000,3000*Math.max(1,opsState.lastErrorCount)));
  throw err;
 }finally{
  opsState.inFlight=false;
  if(opsState.queuedRefresh){
   opsState.queuedRefresh=false;
   if(!document.hidden){
    setTimeout(()=>{refreshArchiveOperations().catch(()=>{});},0);
   }
  }
 }
}
function stopLiveProgressStream(){
 if(liveStreamState.reconnectTimer){clearTimeout(liveStreamState.reconnectTimer);liveStreamState.reconnectTimer=null;}
 if(liveStreamState.abortController){
  try{liveStreamState.abortController.abort('stream_stop');}catch{}
  liveStreamState.abortController=null;
 }
 liveStreamState.connected=false;
 liveStreamState.scope=null;
}
function getLiveProgressScope(){
 switch(document.body.dataset.screen){
  case 'archive-ops': return 'archive';
  case 'archive': return 'documents';
  case 'jobs': return 'jobs';
  default: return 'summary';
 }
}
function syncLiveProgressScope(){
 if(document.body.classList.contains('is-booting')||!canAccessArchive()||document.hidden)return;
 const scope=getLiveProgressScope();
 if(liveStreamState.scope!==scope)stopLiveProgressStream();
 startLiveProgressStream().catch(()=>{});
}
function handleLiveProgressEvent(ev){
 if(!ev||ev.type!=='progress')return;
 if(ev.archive_ops){
  if(ev.scope==='archive'||ev.scope==='full'){
   renderArchiveOperations(ev.archive_ops);
  }else{
   liveBannerState.opsData=ev.archive_ops;
   if(document.body.dataset.screen==='archive')renderArchiveLiveCard(ev.archive_ops);
  }
  opsState.lastErrorCount=0;
  opsState.lastSuccessAt=ev.archive_ops.generated_at||ev.generated_at||new Date().toISOString();
  const metaEl=$('ops-refresh-meta');
  if(metaEl){
   metaEl.textContent=`Canlı akış · ${formatShortTime(opsState.lastSuccessAt)||'az önce'}`;
   metaEl.title=opsState.lastSuccessAt;
  }
  const w=ev.archive_ops.worker||{};
  const isPaused=Boolean((w.is_paused||w.status==='paused'||ev.archive_ops.paused_run)&&!ev.archive_ops.active_run&&!w.pause_requested);
  const srcs=Array.isArray(ev.archive_ops.sources)?ev.archive_ops.sources:[];
  const hasQueued=!isPaused&&(ev.archive_ops.has_queued||srcs.some(s=>Number(s.pending_count||0)>0||Number(s.processing_count||0)>0));
  const nowOpsActive=Boolean(ev.archive_ops.active_run)||hasQueued;
  if(opsState.wasActive&&!nowOpsActive&&['archive','overview','analytics','quality'].includes(document.body.dataset.screen)){
   refresh().catch(()=>{});
  }
  opsState.wasActive=nowOpsActive;
 }
 if(ev.jobs){
  if(ev.scope==='jobs'||ev.scope==='full')renderJobsOverview(ev.jobs);
  else liveBannerState.jobsData=ev.jobs;
  jobsState.wasRunning=Boolean(ev.jobs.is_running||ev.jobs.stop_requested);
 }
 renderLiveActivityBanner();
 if(ev.catalog&&Object.keys(ev.catalog).length){
  document.querySelectorAll('[data-stat]').forEach(el=>{
   const val=ev.catalog[el.dataset.stat];
   if(val!==undefined)el.textContent=number(val);
  });
  const relCountEl=$('relations-count');
  if(relCountEl&&ev.catalog.total_relations!==undefined)relCountEl.textContent=number(ev.catalog.total_relations);
  const docKey=`${ev.catalog.total_documents||0}:${ev.catalog.indexed_documents||0}`;
  const nowMs=Date.now();
  if(document.body.dataset.screen==='archive'&&liveStreamState.lastDocKey&&liveStreamState.lastDocKey!==docKey&&(nowMs-liveStreamState.lastDocSyncAt)>=1800&&!state.busy){
   liveStreamState.lastDocSyncAt=nowMs;
   refreshDocuments().catch(()=>{});
  }
  liveStreamState.lastDocKey=docKey;
 }
}
async function startLiveProgressStream(){
 if(document.hidden||liveStreamState.abortController||!canAccessArchive()||document.body.classList.contains('is-booting'))return;
 if(liveStreamState.reconnectTimer){clearTimeout(liveStreamState.reconnectTimer);liveStreamState.reconnectTimer=null;}
 const controller=new AbortController();
 liveStreamState.abortController=controller;
 const scope=getLiveProgressScope();
 liveStreamState.scope=scope;
 try{
  const params=new URLSearchParams({scope});
  if(scope==='jobs'){
   params.set('doc_limit',String(jobsState.docLimit));
   if(jobsState.docFilter&&jobsState.docFilter!=='all')params.set('doc_filter',jobsState.docFilter);
  }
  const resp=await fetch('/api/live/progress/stream?'+params.toString(),{signal:controller.signal});
  if(!resp.ok||!resp.body||controller.signal.aborted)return;
  liveStreamState.connected=true;
  liveStreamState.retryMs=1000;
  if(opsState.timerId){clearTimeout(opsState.timerId);opsState.timerId=null;}
  if(jobsState.timerId){clearTimeout(jobsState.timerId);jobsState.timerId=null;}
  const reader=resp.body.getReader();
  const decoder=new TextDecoder('utf-8');
  let buf='';
  while(true){
   const {value,done}=await reader.read();
   if(controller.signal.aborted)return;
   if(value)buf+=decoder.decode(value,{stream:true});
   const lines=buf.split('\n');buf=lines.pop()||'';
   for(const line of lines){
    const s=line.trim();
    if(!s)continue;
    try{handleLiveProgressEvent(JSON.parse(s));}catch{}
   }
   if(done)break;
  }
  if(buf.trim()){try{handleLiveProgressEvent(JSON.parse(buf.trim()));}catch{}}
 }catch{
 }finally{
  if(liveStreamState.abortController===controller){
   liveStreamState.abortController=null;
   liveStreamState.connected=false;
   if(!document.hidden&&!state.pageUnloading&&canAccessArchive()){
    scheduleArchiveOpsPoll(opsState.wasActive?1500:5000);
    scheduleJobsPoll(jobsState.wasRunning?1200:6000);
    const waitMs=liveStreamState.retryMs;
    liveStreamState.retryMs=Math.min(10000,Math.round(liveStreamState.retryMs*1.6));
    liveStreamState.reconnectTimer=setTimeout(()=>{syncLiveProgressScope();},waitMs);
   }
  }
 }
}
document.addEventListener('visibilitychange',()=>{
 if(document.hidden){
  stopLiveProgressStream();
 }else if(canAccessArchive()&&!document.body.classList.contains('is-booting')){
  syncLiveProgressScope();
  const screen=document.body.dataset.screen;
  if(screen==='archive-ops'){
   refreshArchiveOperations().catch(()=>{});
  }
  if(screen==='jobs'){
   refreshJobs().catch(()=>{});
  }
 }
});
window.addEventListener('pagehide',()=>{stopLiveProgressStream();});
async function pauseArchiveOperations(){
 const btns=[$('ops-pause-btn'),$('archive-live-pause-btn')].filter(Boolean);
 btns.forEach(b=>{b.disabled=true;});
 try{
  const res=await api('/api/archive/pause',{});
  notice(res.message||'Arşiv işlemi duraklatılıyor. Bu sırada kaynak araştırmasına devam edebilirsiniz.');
  const refreshed=await refreshArchiveOperations().catch(()=>null);
  if(!refreshed)btns.forEach(b=>{b.disabled=false;});
 }catch(err){
  btns.forEach(b=>{b.disabled=false;});
  notice(err.message,true);
 }
}
async function resumeArchiveOperations(){
 const btns=[$('ops-resume-btn'),$('archive-live-resume-btn')].filter(Boolean);
 btns.forEach(b=>{b.disabled=true;});
 try{
  const res=await api('/api/archive/resume',{});
  notice(res.message||'Arşiv işlemi kaldığı yerden devam ettiriliyor.');
  const refreshed=await refreshArchiveOperations().catch(()=>null);
  if(!refreshed)btns.forEach(b=>{b.disabled=false;});
 }catch(err){
  btns.forEach(b=>{b.disabled=false;});
  notice(err.message,true);
 }
}
(()=>{
 const liveOpenBtn=$('live-activity-open-btn');
 if(liveOpenBtn)liveOpenBtn.addEventListener('click',()=>show(liveBannerState.targetView||'archive-ops'));
 const topbarLivePill=$('topbar-live-progress');
 if(topbarLivePill)topbarLivePill.addEventListener('click',()=>show(liveBannerState.targetView||'archive-ops'));
 const opsStartScanBtn=$('ops-start-scan-btn'),opsPauseBtn=$('ops-pause-btn'),opsResumeBtn=$('ops-resume-btn'),opsReconcileBtn=$('ops-reconcile-btn'),opsRetryFailedBtn=$('ops-retry-failed-btn'),opsRefreshBtn=$('ops-refresh-btn');
 const archiveLivePauseBtn=$('archive-live-pause-btn'),archiveLiveResumeBtn=$('archive-live-resume-btn');
 if(opsStartScanBtn)opsStartScanBtn.addEventListener('click',async()=>{opsStartScanBtn.disabled=true;try{const run=await api('/api/archive/scans',{run_kind:'initial_scan'});notice(run.status==='paused'?(run.eta_note||'Tarama kuyruğa alındı.'):'Tarama başlatıldı ('+run.run_id+').');await refreshArchiveOperations();}catch(err){notice(err.message,true);}finally{opsStartScanBtn.disabled=false;}});
 if(opsPauseBtn)opsPauseBtn.addEventListener('click',()=>{pauseArchiveOperations().catch(()=>{});});
 if(opsResumeBtn)opsResumeBtn.addEventListener('click',()=>{resumeArchiveOperations().catch(()=>{});});
 if(archiveLivePauseBtn)archiveLivePauseBtn.addEventListener('click',()=>{pauseArchiveOperations().catch(()=>{});});
 if(archiveLiveResumeBtn)archiveLiveResumeBtn.addEventListener('click',()=>{resumeArchiveOperations().catch(()=>{});});
 if(opsReconcileBtn)opsReconcileBtn.addEventListener('click',async()=>{opsReconcileBtn.disabled=true;try{const res=await api('/api/archive/watcher/reconcile',{});const qCnt=Array.isArray(res.queued_files)?res.queued_files.length:(res.queued||0);notice(res.deferred?res.message:'Eşitleme tamamlandı. '+number(qCnt)+' dosya sıraya alındı.');await refreshArchiveOperations();}catch(err){notice(err.message,true);}finally{opsReconcileBtn.disabled=false;}});
 if(opsRetryFailedBtn)opsRetryFailedBtn.addEventListener('click',async()=>{opsRetryFailedBtn.disabled=true;try{const res=await api('/api/archive/queue/retry-failed',{});notice(`${number(res.retried||0)} öğe yeniden deneme sırasına alındı.`);await refreshArchiveOperations();}catch(err){notice(err.message,true);}finally{opsRetryFailedBtn.disabled=false;}});
 if(opsRefreshBtn)opsRefreshBtn.addEventListener('click',()=>{refreshArchiveOperations().catch(err=>notice(err.message,true));});
})();

 const hardwareState={data:null,loading:false,saving:false};
 function renderHardwareAndCompute(data){
  if(!data||typeof data!=='object')return;
  hardwareState.data=data;
  const hw=data.hardware||{};
  const prefs=data.preferences||{};
  const workloads=Array.isArray(data.workloads)?data.workloads:[];
  syncScanComputeSelects(prefs);

  const metaEl=$('hw-scan-meta');
  if(metaEl){
   metaEl.textContent=hw.scanned_at?`Son tarama: ${formatShortTime(hw.scanned_at)||'az önce'}`:'Tarandı';
  }
  const cpu=hw.cpu||{};
  const cpuVal=$('hw-cpu-val'),cpuSub=$('hw-cpu-sub');
  if(cpuVal)cpuVal.textContent=cpu.name||'CPU';
  if(cpuSub)cpuSub.textContent=`${number(cpu.logical_cores||1)} mantıksal çekirdek · Önerilen OCR iş parçacığı: ${number(cpu.recommended_ocr_threads||2)}`;

  const mem=hw.memory||{};
  const ramVal=$('hw-ram-val'),ramSub=$('hw-ram-sub');
  if(ramVal)ramVal.textContent=mem.total_gb!=null?`${mem.total_gb} GB RAM`:'Bilinmiyor';
  if(ramSub)ramSub.textContent=mem.available_gb!=null?`Kullanılabilir bellek: ${mem.available_gb} GB`:'Sistem belleği';

  const gpus=Array.isArray(hw.gpus)?hw.gpus:[];
  const gpuVal=$('hw-gpu-val'),gpuSub=$('hw-gpu-sub');
  if(gpus.length){
   const g=gpus[0];
   if(gpuVal)gpuVal.textContent=g.name||'Ekran Kartı';
   if(gpuSub)gpuSub.textContent=`Bellek: ${number(g.vram_free_mb||0)} / ${number(g.vram_total_mb||0)} MB · Sürücü: ${g.driver_version||'—'}`;
  }else{
   if(gpuVal)gpuVal.textContent='Harici ekran kartı algılanmadı';
   if(gpuSub)gpuSub.textContent='Ekran kartı gerektiren işlemler işlemci üzerinden çalıştırılır.';
  }

  const doc=hw.docling_env||{};
  const docVal=$('hw-docling-val'),docSub=$('hw-docling-sub');
  if(docVal)docVal.textContent=doc.configured?(doc.cuda_available?'Belge Çözümleyici · Ekran Kartı Hazır':'Belge Çözümleyici · İşlemci Modu'):'Belge çözümleyici ortamı bulunamadı';
  if(docSub){
   if(!doc.configured)docSub.textContent=doc.error||'Belge çözümleme ortamı kurulu değil.';
   else docSub.textContent=`Altyapı ${doc.torch_version||'yok'} · Ekran Kartı Desteği: ${doc.cuda_available?'Evet':'Hayır'} · Hızlı Metin Tanıma: ${doc.rapidocr_available?'Hazır':'Yok'}`;
  }

  const ol=hw.ollama||{};
  const olVal=$('hw-ollama-val'),olSub=$('hw-ollama-sub');
  if(olVal)olVal.textContent=ol.online?'Çevrimiçi':'Çevrimdışı';
  if(olSub){
   const running=Array.isArray(ol.running_models)?ol.running_models:[];
   if(running.length){
    olSub.textContent='Etkin: '+running.map(m=>`${m.name} (${m.processor||'—'})`).join(', ');
   }else{
    olSub.textContent=ol.online?`Adres: ${ol.base_url||'yerel'} · Etkin yüklü model yok`:'Yerel model servisi yanıt vermiyor.';
   }
  }

  const qd=hw.qdrant||{};
  const qdVal=$('hw-qdrant-val'),qdSub=$('hw-qdrant-sub');
  if(qdVal)qdVal.textContent=qd.enabled?`Etkin (${qd.active_mode==='remote'?'Harici Sunucu':'Yerel Depo'})`:'Devre dışı';
  if(qdSub)qdSub.textContent=`Sunucu (${qd.server_url||'http://127.0.0.1:6333'}): ${qd.server_reachable?'Erişilebilir':'Kapalı'} · Kapsayıcı: ${qd.docker_installed?'Var':'Yok'}`;

  const listEl=$('compute-workloads-list');
  const qUrlWrap=$('compute-qdrant-url-wrap'),qUrlInput=$('compute-qdrant-url');
  if(qUrlInput&&prefs.qdrant_url!==undefined&&document.activeElement!==qUrlInput){
   qUrlInput.value=prefs.qdrant_url||(qd.server_url||'http://127.0.0.1:6333');
  }
  if(listEl){
   listEl.replaceChildren();
   const syncQdrantVisibility=()=>{
    const qSel=listEl.querySelector('select[data-workload-key="qdrant_mode"]');
    if(qUrlWrap&&qSel)qUrlWrap.hidden=qSel.value!=='server_cpu';
   };
   workloads.forEach(w=>{
    const row=document.createElement('div');row.className='workload-row';
    const meta=document.createElement('div');meta.className='workload-meta';
    const title=document.createElement('strong');title.textContent=w.title||w.key;
    const desc=document.createElement('p');desc.textContent=w.description||'';
    meta.append(title,desc);

    const ctrl=document.createElement('div');ctrl.className='workload-control';
    const lbl=document.createElement('label');lbl.className='sr-only';
    const selId=`compute-select-${w.key}`;
    lbl.setAttribute('for',selId);lbl.textContent=w.title||w.key;
    const sel=document.createElement('select');
    sel.id=selId;
    sel.dataset.workloadKey=w.key;

    const note=document.createElement('p');note.className='workload-option-note';
    const opts=Array.isArray(w.options)?w.options:[];
    opts.forEach(opt=>{
     const o=document.createElement('option');
     o.value=String(opt.value);
     let text=String(opt.label||opt.value);
     if(opt.available===false&&!text.includes('Kullanılamıyor'))text+=' (Yedekli / Kullanılamıyor)';
     o.textContent=text;
     sel.append(o);
    });
    if(w.current!==undefined&&w.current!==null)sel.value=String(w.current);
    const updateNote=()=>{
     const chosen=opts.find(o=>String(o.value)===sel.value);
     note.textContent=chosen?(chosen.detail||''):'';
     if(w.key==='qdrant_mode')syncQdrantVisibility();
    };
    sel.addEventListener('change',updateNote);
    updateNote();
    ctrl.append(lbl,sel,note);
    row.append(meta,ctrl);
    listEl.append(row);
   });
   syncQdrantVisibility();
  }
 }
 async function refreshHardwareAndCompute(forceRefresh=false,signal){
  if(hardwareState.loading)return hardwareState.data;
  hardwareState.loading=true;
  const scanBtn=$('hw-scan-btn');
  if(scanBtn)scanBtn.disabled=true;
  try{
   const data=forceRefresh
    ? await api('/api/system/hardware/scan',{})
    : await api('/api/system/hardware',undefined,undefined,{signal});
   renderHardwareAndCompute(data);
   if(forceRefresh)notice('Sistem donanımı yeniden tarandı.');
   return data;
  }catch(err){
   notice(err.message,true);
   throw err;
  }finally{
   hardwareState.loading=false;
   if(scanBtn)scanBtn.disabled=false;
  }
 }
 async function saveComputeSettings(event){
  event.preventDefault();
  if(hardwareState.saving)return;
  hardwareState.saving=true;
  const btn=$('compute-save-btn'),resEl=$('compute-save-result');
  if(btn)btn.disabled=true;
  if(resEl)resEl.textContent='Birim tercihleri uygulanıyor…';
  try{
   const payload={};
   document.querySelectorAll('#compute-workloads-list select[data-workload-key]').forEach(sel=>{
    const key=sel.dataset.workloadKey;
    if(!key)return;
    payload[key]=key==='ocr_threads'?Number(sel.value||0):sel.value;
   });
   const qUrlInput=$('compute-qdrant-url');
   if(payload.qdrant_mode==='server_cpu'&&qUrlInput&&qUrlInput.value.trim()){
    payload.qdrant_url=qUrlInput.value.trim();
   }
   const updated=await api('/api/system/compute',payload,'PUT');
   renderHardwareAndCompute(updated);
   if(resEl)resEl.textContent='İşlem birimi tercihleri kaydedildi ve çalışma zamanına uygulandı.';
   notice('İşlem birimi tercihleri kaydedildi.');
   refresh().catch(()=>{});
  }catch(err){
   if(resEl)resEl.textContent=err.message||'Ayarlar kaydedilemedi.';
   notice(err.message,true);
  }finally{
   hardwareState.saving=false;
   if(btn)btn.disabled=false;
  }
 }
 (()=>{
  const scanBtn=$('hw-scan-btn');
  if(scanBtn)scanBtn.addEventListener('click',()=>{refreshHardwareAndCompute(true).catch(()=>{});});
  const form=$('compute-settings-form');
  if(form)form.addEventListener('submit',saveComputeSettings);
 })();

 if(window.matchMedia('(max-width:720px)').matches)document.querySelector('.rail-history').open=false;
 $('app-splash-retry').addEventListener('click',bootstrapApp);
 bootstrapApp();


let sourceDocumentId=null,sourceRequest=0,activeSourceQuestionCtx=null;
function citationHref(source){
 const url=String(source.url||'');
 if(source.source_type==='archive_live')return /^\/api\/archive\/live\/(?:queue|document)\/\d+\?/.test(url)?url:'';
 return /^https?:\/\//i.test(url)?url:'';
}
function citationLocation(source){
 const address=String(source.cell_address||source.cell_range||'');
 const split=address.lastIndexOf('!');
 const sheet=split<0?source.sheet_name:address.slice(0,split).replace(/^'(.*)'$/,'$1').replace(/''/g,"'");
 const cell=split<0?address:address.slice(split+1);
 if(sheet&&(cell||source.row_index!=null))return {sheet,cell,row:cell?null:source.row_index};
 return Number(source.page_number)>0?{page:source.page_number}:null;
}
function citationLocationLabel(source){
 const loc=citationLocation(source);
 if(loc?.sheet)return loc.cell?`${loc.sheet}!${loc.cell}`:`${loc.sheet} · Satır ${loc.row}`;
 return loc?.page?`s. ${loc.page}`:'';
}
function openCitation(source){
 return openSource(source.doc_id,source.version_id??null,null,source);
}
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
async function openSource(docId,preferredVersionId=null,questionCtx=null,citation=null){
 if(!canAccessArchive()){
  openAuthDialog('Belge içeriğini görüntülemek için giriş yapın.');
  return;
 }
 sourceDocumentId=docId;const token=++sourceRequest;
 activeSourceQuestionCtx=(questionCtx&&typeof questionCtx.onSelect==='function')?questionCtx:null;
 syncSourceQuestionBar();
 const sourceDialog=$('source-dialog'),sourceInfo=$('source-info'),sourceVersion=$('source-version');
 if(!sourceDialog.open)sourceDialog.showModal();
 sourceInfo.textContent='Kaynak geçmişi yükleniyor…';$('source-text').textContent='';$('source-sections').replaceChildren();$('source-card').replaceChildren();
 $('source-cells').hidden=true;$('source-pdf-page').hidden=true;$('source-original').hidden=true;$('source-location').textContent='';
 try{const versions=await api(`/api/archive/documents/${docId}/versions`);if(token!==sourceRequest)return;
 sourceVersion.replaceChildren(...versions.map(v=>new Option(`Sürüm ${v.version_number}${v.is_active?' · Güncel':' · Geçmiş'} · ${v.recorded_at.slice(0,10)}`,String(v.id))));
 if(preferredVersionId!=null){
  if(!versions.some(v=>String(v.id)===String(preferredVersionId))){sourceVersion.selectedIndex=-1;sourceInfo.textContent='Atıfta belirtilen belge sürümü bulunamadı.';return;}
  sourceVersion.value=String(preferredVersionId);
 }
 if(versions.length)await loadSourceVersion(citation);else sourceInfo.textContent='Sürüm bulunamadı.';
 }catch(error){if(token===sourceRequest)sourceInfo.textContent=error.message;}
}
async function loadSourceVersion(citation=null){
 const token=++sourceRequest,docId=sourceDocumentId,version=$('source-version').value;
 const sourceInfo=$('source-info'),sourceOriginal=$('source-original'),sourceSections=$('source-sections'),sourceCard=$('source-card'),sourceText=$('source-text'),sourceSectionTitle=$('source-section-title'),sourceLocation=$('source-location');
 const sourceCells=$('source-cells'),pdfPage=$('source-pdf-page');
 sourceInfo.textContent='Sürüm yükleniyor…';sourceOriginal.hidden=true;sourceSectionTitle.textContent='Kaynak metni';sourceLocation.textContent='';
 sourceText.hidden=false;sourceText.textContent='';sourceCells.hidden=true;sourceCells.replaceChildren();pdfPage.hidden=true;
 try{const base=`/api/archive/documents/${docId}/versions/${version}`;
 const loc=citation&&citationLocation(citation);
 const params=new URLSearchParams(Object.entries(loc||{}).filter(([,value])=>value!=null&&value!==''));
 const [data,hierarchy,position]=await Promise.all([api(base+'/source'),api(base+'/hierarchy'),
  loc?api(`${base}/location?${params}`).catch(error=>({error:error.message})):null]);if(token!==sourceRequest)return;
 $('source-path').textContent=data.file_path;sourceSections.replaceChildren();sourceCard.replaceChildren();
 sourceOriginal.href=base+'/original';sourceOriginal.hidden=!data.version.is_active;
 if(loc?.page&&data.version.is_active&&/\.pdf$/i.test(data.file_path)){
  pdfPage.href=`${base}/original?inline_pdf=true#page=${loc.page}`;
  pdfPage.hidden=false;
 }
 const ex=data.extraction;
 sourceInfo.textContent=[`Sürüm ${data.version.version_number} · SHA-256: ${data.version.sha256}`,ex?.status_detail||data.notice,...(ex?.quality_warnings||[])].filter(Boolean).join('\n');
 function display(section,activeBtn){
 sourceSections.querySelectorAll('button').forEach(b=>b.classList.toggle('active',b===activeBtn));
 sourceText.hidden=false;sourceCells.hidden=true;
 sourceSectionTitle.textContent=section?section.title:'Tam kaynak metni';
 sourceLocation.textContent=section?(section.page_start?`Sayfa ${section.page_start}–${section.page_end}`:'Fiziksel sayfa numarası yok / bilinmiyor')+' · '+section.section_path:'Normalize edilmiş kaynak metni';
 sourceText.textContent=section?(ex.full_text.slice(section.char_start,section.char_end)||section.title):ex.full_text;
 sourceCard.replaceChildren();const card=section?hierarchy.section_profiles.find(p=>p.section_id===section.section_id):hierarchy.document_profiles[0];
 if(card){const heading=document.createElement('h3');heading.textContent='Anlam kartı';const status=document.createElement('p');status.textContent='Durum: '+({draft:'Taslak',model_generated:'Model üretimi',legacy_unverified:'Eski, doğrulanmamış kayıt'}[card.analysis_state]||card.analysis_state);const summary=document.createElement('p');summary.textContent=card.summary||card.overall_summary;sourceCard.append(heading,status,summary);}
 }
 const sectionButtons=[];
 if(ex){
  const all=document.createElement('button');all.type='button';all.className='text-button';all.textContent='Tam kaynak metni';all.addEventListener('click',()=>display(null,all));sourceSections.append(all);
  (ex.sections||[]).forEach(section=>{const button=document.createElement('button');button.type='button';button.className='text-button';button.textContent=section.section_path;button.addEventListener('click',()=>display(section,button));sourceSections.append(button);sectionButtons.push([section,button]);});
  if(!loc){const selected=sectionButtons.find(([section])=>citation?.section_id!=null&&String(section.section_id)===String(citation.section_id));display(...(selected||[null,all]));}
 }
 if(loc){
  const button=document.createElement('button');button.type='button';button.className='text-button';button.textContent='Atıf konumu';sourceSections.prepend(button);
  button.addEventListener('click',()=>{
   sourceSections.querySelectorAll('button').forEach(b=>b.classList.toggle('active',b===button));
   sourceSectionTitle.textContent=loc.page?`Sayfa ${loc.page}`:loc.sheet;
   sourceLocation.textContent=loc.cell?`Hücre ${loc.cell}`:loc.row!=null?`Satır ${loc.row}`:'';
   sourceCard.replaceChildren();sourceText.hidden=position?.kind==='cells';sourceCells.hidden=!sourceText.hidden;
   sourceText.replaceChildren();sourceText.scrollTop=0;sourceCells.replaceChildren();
   if(position?.kind==='page'){
    const quote=String(citation.excerpt||citation.snippet||'').trim();
    const index=quote.length>=8?position.text.indexOf(quote):-1;
    if(index>=0){
     const mark=document.createElement('mark');mark.textContent=quote;
     sourceText.append(position.text.slice(0,index),mark,position.text.slice(index+quote.length));
     sourceText.scrollTop=mark.getBoundingClientRect().top-sourceText.getBoundingClientRect().top-24;
    }else sourceText.textContent=position.text;
   }else if(position?.kind==='cells'){
    const table=document.createElement('table');table.setAttribute('aria-label',`Atıf hücreleri · ${loc.sheet}`);
    const header=table.createTHead().insertRow();
    ['Hücre','Sütun','Değer'].forEach(text=>{const th=document.createElement('th');th.scope='col';th.textContent=text;header.append(th);});
    const body=table.createTBody();
    position.cells.forEach(cell=>{const row=body.insertRow();[cell.address,cell.header,cell.value].forEach(value=>{row.insertCell().textContent=value??'';});});
    sourceCells.append(table);
    if(position.limited){const note=document.createElement('p');note.textContent='Bu görünüm en fazla 250 hücre gösterir.';sourceCells.append(note);}
   }else sourceText.textContent=position?.error||'Atıf konumu bu sürümde görüntülenemiyor.';
  });
  button.click();
 }
 }catch(error){if(token===sourceRequest)sourceInfo.textContent=error.message;}
}
function closeSourceDialog(){
 const sourceDialog=$('source-dialog');
 if(sourceDialog.open)sourceDialog.close();
 sourceRequest++;
 activeSourceQuestionCtx=null;
 syncSourceQuestionBar();
}
(()=>{
 $('source-close').addEventListener('click',closeSourceDialog);
 $('source-dialog').addEventListener('close',()=>{activeSourceQuestionCtx=null;syncSourceQuestionBar();});
 const sourceSelectBtn=$('source-select-for-question');
 if(sourceSelectBtn){
  sourceSelectBtn.addEventListener('click',()=>{
   const ctx=activeSourceQuestionCtx;
   closeSourceDialog();
   if(ctx&&typeof ctx.onSelect==='function')ctx.onSelect();
  });
 }
 $('source-version').addEventListener('change',loadSourceVersion);
})();

function stripDuplicateSources(value){
 const lines=String(value??'').split(/\r?\n/);
 let fence=null;
 for(let i=0;i<lines.length;i++){
  const line=lines[i].trim();
  const marker=line.match(/^(`{3,}|~{3,})/)?.[1];
  if(marker){
   if(!fence)fence=marker;
   else if(marker[0]===fence[0]&&marker.length>=fence.length)fence=null;
   continue;
  }
  if(fence||!/^(?:#{1,6}\s+)?(?:\*\*|__)?Dayanak\s+Kaynaklar\s*:?(?:\*\*|__)?\s*:?\s*#*$/i.test(line))continue;
  let start=i;
  while(start>0&&!lines[start-1].trim())start--;
  if(start>0&&/^\s*-{3,}\s*$/.test(lines[start-1]))start--;
  const body=lines.slice(0,start).join('\n').trimEnd();
  if(!body)continue;
  let end=i+1;
  while(end<lines.length&&!lines[end].trim())end++;
  while(end<lines.length&&/^(?:[-*+]|\d+[.)])\s+/.test(lines[end].trim())){
   end++;
   while(end<lines.length&&(!lines[end].trim()||/^\s{2,}\S/.test(lines[end])))end++;
  }
  if(lines.slice(i+1,end).some(entry=>entry.trim())||end===lines.length){
   const rest=lines.slice(end).join('\n');
   return rest?`${body}\n\n${rest}`:body;
  }
 }
 return String(value??'');
}

// Render common operators without interpreting HTML or changing code blocks.
function normalizeAnswerMath(text){
 const symbols={approx:'≈',simeq:'≃',times:'×',cdot:'·',div:'÷',pm:'±',mp:'∓',
  leq:'≤',le:'≤',geq:'≥',ge:'≥',neq:'≠',ne:'≠',equiv:'≡',lt:'<',gt:'>',infty:'∞',
  sum:'∑',to:'→',rightarrow:'→'};
 const convert=tex=>{
  if(!tex.trim())return null;
  const normalized=tex
   .replace(/\\([a-zA-Z]+)\b/g,(match,name)=>symbols[name]??match)
   .replace(/\\([%$])/g,'$1')
   .replace(/\\(?:[,;!]|quad\b|qquad\b)/g,' ')
   .replace(/\\(?:text|mathrm)\{([^{}\\]+)\}/g,'$1');
  if(/[\\{}]/.test(normalized))return null;
  return normalized!==tex||/[0-9]/.test(normalized)&&/[=+×÷−*/^<≤>≥≈−]/.test(normalized)
   ?normalized.trim():null;
 };
 return String(text).replace(
  /\$\$([^$\n]+)\$\$|(?<![\\$])\$([^$\n]+)\$(?![$\d])|\\\((.*?)\\\)|\\\[(.*?)\\\]|(^|[\s(=])\\([a-zA-Z]+)\b(?![\\/])/g,
  (match,display,inline,parentheses,brackets,prefix,operator)=>{
   if(operator)return symbols[operator]?prefix+symbols[operator]:match;
   return convert(display??inline??parentheses??brackets)??match;
  }
 );
}

// Render a safe Markdown subset using DOM nodes only (no innerHTML).
function renderAnswer(value,sources=[]){
 const root=document.createElement('div');root.className='answer-content';
 const sourceList=Array.isArray(sources)?sources:[];
 const rawExports=Array.isArray(arguments[2])?arguments[2]:[];
 const exportList=rawExports.filter(f=>f&&typeof f.download_url==='string'&&/^\/api\/export\/(?:file|pdf)\/[A-Za-z0-9._-]+(?:\?[^\s)]*)?$/.test(f.download_url)&&(!f.validation||f.validation.valid!==false));
 const renderedExportUrls=new Set();
 const createInlineExportAnchor=(label,url,fname)=>{
  const a=document.createElement('a');
  a.className='inline-export-link';
  a.href=url;
  a.setAttribute('download',fname||'dosya');
  a.textContent=label;
  renderedExportUrls.add(url);
  return a;
 };
 const findMatchingExport=(rawStr)=>{
  const low=String(rawStr||'').toLocaleLowerCase('tr-TR');
  for(const f of exportList){
   if(renderedExportUrls.has(f.download_url))continue;
   const urlName=f.download_url.split('?')[0].split('/').pop()||'';
   const candidates=[String(f.file_name||'').trim(),urlName].filter(Boolean);
   for(const cand of candidates){
    const idx=low.indexOf(cand.toLocaleLowerCase('tr-TR'));
    if(idx>=0)return {file:f,idx,len:cand.length};
   }
  }
  return null;
 };
 const appendTextWithExports=(parentEl,rawStr)=>{
  const textStr=String(rawStr||'');
  if(!textStr)return;
  if(!exportList.length){parentEl.append(document.createTextNode(textStr));return;}
  const hit=findMatchingExport(textStr);
  if(hit){
   if(hit.idx>0)appendTextWithExports(parentEl,textStr.slice(0,hit.idx));
   parentEl.append(createInlineExportAnchor(textStr.slice(hit.idx,hit.idx+hit.len),hit.file.download_url,hit.file.file_name||'dosya'));
   if(hit.idx+hit.len<textStr.length)appendTextWithExports(parentEl,textStr.slice(hit.idx+hit.len));
   return;
  }
  const unlinked=exportList.filter(f=>!renderedExportUrls.has(f.download_url));
  if(unlinked.length===1){
   const phraseRe=/(buradan\s+indirebilirsiniz|buradan\s+indir(?:in)?|aşağıdan\s+indirebilirsiniz|tıklayarak\s+indirebilirsiniz|aşağıdaki\s+bağlantı(?:dan| üzerinden)(?:\s+indirebilirsiniz)?)/i;
   const pm=textStr.match(phraseRe);
   if(pm&&typeof pm.index==='number'){
    if(pm.index>0)parentEl.append(document.createTextNode(textStr.slice(0,pm.index)));
    parentEl.append(createInlineExportAnchor(pm[0],unlinked[0].download_url,unlinked[0].file_name||'dosya'));
    const rest=textStr.slice(pm.index+pm[0].length);
    if(rest)parentEl.append(document.createTextNode(rest));
    return;
   }
  }
  parentEl.append(document.createTextNode(textStr));
 };
 const normSrcName=s=>String(s||'').replace(/\\/g,'/').split('/').pop().replace(/[\u00a0\u202f\s]+/g,' ').trim().toLocaleLowerCase('tr-TR');
 const findSource=(href,label)=>{
  if(!sourceList.length)return null;
  let decoded=String(href||'');
  try{decoded=decodeURIComponent(decoded);}catch{}
  const candidates=[normSrcName(decoded.replace(/#page=\d+$/i,'')),normSrcName(label)].filter(Boolean);
  for(const c of candidates){
   const exact=sourceList.filter(s=>s&&s.doc_id&&(normSrcName(s.file_name)===c||normSrcName(s.title)===c));
   if(new Set(exact.map(s=>s.doc_id)).size===1)return exact[0];
   if(exact.length)return null;
  }
  for(const c of candidates){
   const stem=c.replace(/\.[a-z0-9]{1,6}$/,'');
   if(stem.length<3)continue;
   const partial=sourceList.filter(s=>{
    if(!s||!s.doc_id)return false;
    const fn=normSrcName(s.file_name);
    const fnStem=fn.replace(/\.[a-z0-9]{1,6}$/,'');
    return fn&&((fnStem&&fnStem===stem)||fn.includes(c)||c.includes(fn));
   });
   if(new Set(partial.map(s=>s.doc_id)).size===1)return partial[0];
  }
  return null;
 };
 const inlineCitation=(docId,versionId,label)=>{
  const candidates=sourceList.filter(s=>Number(s?.doc_id)===docId&&(versionId==null||Number(s.version_id)===versionId));
  const page=label.match(/(?:#page=|(?:\bsayfa|\bs\.)\s*:?\s*)(\d+)/i)?.[1];
  const located=candidates.filter(s=>page?Number(s.page_number)===Number(page):citationLocation(s)||s.section_id);
  const locations=new Set(located.map(s=>JSON.stringify([s.version_id,citationLocation(s)||s.section_id])));
  return locations.size===1?located[0]:{doc_id:docId,version_id:versionId};
 };
 const sourceButton=(label,source)=>{
  const btn=document.createElement('button');btn.type='button';btn.className='inline-source-link';
  btn.textContent=label;btn.addEventListener('click',()=>openCitation(source));
  return btn;
 };
 const inline=(target,text)=>{
  const pattern=/(\[[^\]]+]\(#source:doc=\d+(?:&(?:ver|page|sheet|cell)=[^&\s)]+)*\)|\[[^\]]+]\((?:https?:\/\/[^)\s]+|file:\/\/[^)\n]+|\/api\/export\/(?:file|pdf)\/[^)\s]+)\)|\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)/g;
  const parts=String(text).split(pattern);
  for(const [index,part] of parts.entries()){
   if(!part)continue;
   const sm=part.match(/^\[([^\]]+)]\(#source:(doc=\d+(?:&(?:ver|page|sheet|cell)=[^&\s)]+)*)\)$/);
   if(sm){
    const params=new URLSearchParams(sm[2]);
    let source=inlineCitation(Number(params.get('doc')),Number(params.get('ver'))||null,sm[1]);
    const explicitPage=Number(params.get('page'));
    if(explicitPage>0)source={...source,page_number:explicitPage,sheet_name:null,cell_address:null,row_index:null};
    else if(params.has('sheet')&&params.has('cell')){
     source={...source,sheet_name:params.get('sheet'),cell_address:params.get('cell')};
    }
    target.append(sourceButton(sm[1],source));
    continue;
   }
   const em=part.match(/^\[([^\]]+)]\((\/api\/export\/(?:file|pdf)\/[A-Za-z0-9._-]+(?:\?[^\s)]*)?)\)$/);
   if(em){
    const matchedExp=exportList.find(f=>f.download_url===em[2]);
    const fname=(matchedExp&&matchedExp.file_name)||em[2].split('?')[0].split('/').pop()||'dosya';
    target.append(createInlineExportAnchor(em[1],em[2],fname));
    continue;
   }
   const fm=part.match(/^\[([^\]]+)]\((file:\/\/[^)\n]+)\)$/);
   if(fm){
    const matched=findSource(fm[2],fm[1]);
    if(matched){
     const docId=Number(matched.doc_id);
     const verId=matched.version_id!=null?Number(matched.version_id):null;
     const versions=new Set(sourceList.filter(s=>Number(s?.doc_id)===docId).map(s=>s.version_id));
     target.append(sourceButton(fm[1],inlineCitation(docId,versions.size===1?verId:null,`${fm[1]} ${fm[2]}`)));
    }else{
     const span=document.createElement('span');
     span.className='inline-source-tag';
     span.textContent=fm[1];
     target.append(span);
    }
    continue;
   }
   const lm=part.match(/^\[([^\]]+)]\((https?:\/\/[^)\s]+)\)$/);
   if(lm){const a=document.createElement('a');a.href=lm[2];a.target='_blank';a.rel='noopener noreferrer';a.textContent=lm[1];target.append(a);}
   else if(part.startsWith('**')&&part.endsWith('**')&&part.length>4){const el=document.createElement('strong');appendTextWithExports(el,normalizeAnswerMath(part.slice(2,-2)));target.append(el);}
   else if(part.startsWith('`')&&part.endsWith('`')&&part.length>2){
    const label=part.slice(1,-1);
    const documents=sourceList.filter(s=>s?.doc_id&&s.file_name&&normSrcName(s.file_name)===normSrcName(label));
    if(new Set(documents.map(s=>s.doc_id)).size===1){
     const locator=parts[index+1]?.match(/^\s*\(\s*(?:sayfa|s\.)\s*:?\s*\d+\s*\)/i)?.[0]||'';
     const source=inlineCitation(Number(documents[0].doc_id),null,locator);
     if(citationLocation(source)){target.append(sourceButton(label,source));continue;}
    }
    const el=document.createElement('code');appendTextWithExports(el,label);target.append(el);
   }
   else if(part.startsWith('*')&&part.endsWith('*')&&part.length>2){const el=document.createElement('em');appendTextWithExports(el,normalizeAnswerMath(part.slice(1,-1)));target.append(el);}
   else appendTextWithExports(target,normalizeAnswerMath(part));
  }
 };
 const measureIndent=s=>{let n=0;for(const ch of String(s||'')){if(ch===' ')n+=1;else if(ch==='\t')n+=2;else break;}return n;};
 const normalized=(sourceList.length?stripDuplicateSources(value):String(value)).replace(/\r\n/g,'\n').replace(/[\u00a0\u202f]/g,' ');
 const lines=normalized.split('\n');
 let listStack=[],inCode=false,codeLines=[],codeLanguage='';
 const appendFence=()=>{
  const body=codeLines.join('\n');
  const documentTitle=/^#{1,6}\s+.*(?:atama yaz[ıi]s[ıi]|görevlendirme yaz[ıi]s[ıi]|dilekçe|tutanak|sipariş listesi)/im;
  if(['markdown','md'].includes(codeLanguage)||(['','text','plaintext'].includes(codeLanguage)&&documentTitle.test(body.toLocaleLowerCase('tr-TR')))){
   const preview=renderAnswer(body,sourceList,exportList.filter(f=>!renderedExportUrls.has(f.download_url)));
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
   listStack=[];
   if(!inCode){inCode=true;codeLines=[];codeLanguage=trimmed.slice(3).trim().toLowerCase();}
   else{appendFence();inCode=false;}
   continue;
  }
  if(inCode){codeLines.push(line);continue;}
  if(trimmed==='$$'||trimmed==='\\['){
   const closing=trimmed==='$$'?'$$':'\\]';
   const end=lines.findIndex((entry,index)=>index>i&&entry.trim()===closing);
   if(end>i){
    const formula=lines.slice(i+1,end).map(entry=>entry.trim()).join(' ');
    const enclosed=trimmed+formula+closing;
    const math=normalizeAnswerMath(enclosed);
    if(math!==enclosed){
     listStack=[];
     const p=document.createElement('p');p.textContent=math;root.append(p);
     i=end;
     continue;
    }
   }
  }
  if(!trimmed){listStack=[];continue;}
  if(/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)){listStack=[];root.append(document.createElement('hr'));continue;}
  if(trimmed.includes('|')&&i+1<lines.length&&isTableSep(lines[i+1])){
   listStack=[];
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
     else if(/^(okunamadı)$/.test(low)||/(işten ayrılış|ayrıldı|pasif|hata|bozuk|iptal|reddedildi|uygunsuz|kritik|hayır)/.test(low))td.className='cell-bad';
     else if(/^(çelişkili|kontrol edilmedi|incelenen kaynaklarda bulunamadı)$/.test(low)||/(beklemede|uyarı|eksik|kısmi|taslak|ocr)/.test(low))td.className='cell-warn';
     else if(/^(kaynakla doğrulandı|kullanıcı beyanı|aktif|sağlıklı|tamamlandı|onaylandı|uygun|başarılı|evet|mevcut|işe giriş)/.test(low))td.className='cell-ok';
     tr.append(td);
    }
    tbody.append(tr);
   }
   tbl.append(tbody);wrap.append(tbl);root.append(wrap);continue;
  }
  const quote=line.match(/^>\s?(.*)$/);
  if(quote){listStack=[];const bq=document.createElement('blockquote');inline(bq,quote[1]);root.append(bq);continue;}
  const heading=line.match(/^(#{1,6})\s+(.+)$/);
  if(heading){listStack=[];const el=document.createElement(heading[1].length<=3?'h3':'h4');inline(el,heading[2]);root.append(el);continue;}
  const bullet=line.match(/^(\s*)(?:([-*•])|(\d+)[.)])\s+(.+)$/);
  if(bullet){
   const indent=measureIndent(bullet[1]);
   const ordered=Boolean(bullet[3]);
   const startNum=bullet[3]?Number(bullet[3]):1;
   while(listStack.length>1&&indent<listStack[listStack.length-1].indent)listStack.pop();
   if(listStack.length&&indent<listStack[listStack.length-1].indent)listStack.pop();
   if(listStack.length&&indent===listStack[listStack.length-1].indent&&ordered!==listStack[listStack.length-1].ordered)listStack.pop();
   let ctx=listStack[listStack.length-1];
   if(!ctx){
    const olul=document.createElement(ordered?'ol':'ul');
    if(ordered&&startNum>1)olul.start=startNum;
    root.append(olul);
    ctx={el:olul,indent,ordered,lastLi:null};
    listStack.push(ctx);
   }else if(indent>ctx.indent){
    const nested=document.createElement(ordered?'ol':'ul');
    if(ordered&&startNum>1)nested.start=startNum;
    (ctx.lastLi||ctx.el).append(nested);
    ctx={el:nested,indent,ordered,lastLi:null};
    listStack.push(ctx);
   }
   const li=document.createElement('li');
   inline(li,bullet[4]);
   ctx.el.append(li);
   ctx.lastLi=li;
   continue;
  }
  const lineIndent=measureIndent(line);
  if(listStack.length){
   const top=listStack[listStack.length-1];
   if(top.lastLi&&lineIndent>=top.indent+2){
    const detail=document.createElement('div');
    detail.className='list-detail';
    inline(detail,trimmed);
    top.lastLi.append(detail);
    continue;
   }
  }
  listStack=[];
  const p=document.createElement('p');
  inline(p,trimmed);
  root.append(p);
 }
 if(inCode&&codeLines.length)appendFence();
 return root;
}
$('today-label').textContent=new Intl.DateTimeFormat('tr-TR',{day:'numeric',month:'long',year:'numeric'}).format(new Date());


const workspaceMenu = $('workspace-menu');
$('workspace-menu-open').addEventListener('click', () => {
 closeModelPicker();
 closeAttachPopover();
 closeAllChatSessionMenus();
 workspaceMenu.showModal();
});
workspaceMenu.addEventListener('click', event => {
 if (!event.target.closest('.chat-more-btn, .chat-session-menu')) {
  closeAllChatSessionMenus();
 }
 if (event.target === workspaceMenu || event.target.closest('[data-view], #new-chat-btn, .chat-session-btn, [data-open-model-manager], #install-app, #sidebar-profile-btn')) {
  workspaceMenu.close();
 }
});
document.addEventListener('click', event => {
 const pop = $('model-picker-popover');
 if (pop && !pop.hidden && !event.target.closest('.studio-model')) {
  closeModelPicker();
 }
 const attachPop = $('composer-attach-popover');
 if (attachPop && !attachPop.hidden && !event.target.closest('#composer-attach-wrap')) {
  closeAttachPopover();
 }
 if (!event.target.closest('.chat-session-item')) {
  closeAllChatSessionMenus();
 }
});
document.addEventListener('keydown', event => {
 if (event.key === 'Escape') {
  closeModelPicker();
  closeAttachPopover();
  closeAllChatSessionMenus();
 }
});
document.querySelector('[data-panel="research"]').addEventListener('click', event => {
 const starter = event.target.closest('[data-draft]');
 if (!starter) return;
 const query = $('query');
 if (!query.value.trim()) query.value = starter.dataset.draft;
 query.focus();
 query.setSelectionRange(query.value.length, query.value.length);
});

/* ============================================================================
   E-posta Asistanı Ön Yüz Denetleyicisi
   ============================================================================ */
const mailState = {
 activeTab: 'drafts',
 overview: null,
 accounts: [],
 drafts: [],
 tenders: [],
 tenderSummary: null,
 messages: [],
 searchResults: null,
 googleOAuth: null,
 defaultDraftModel: '',
 activeOAuthFlow: null,
 autoRefreshTimer: null,
 sigVersions: {},
 busy: false
};

function formatMailModelLabel(value) {
 const val = String(value || '').trim();
 if (!val) return 'Otomatik (Bulut)';
 if (val.startsWith('api:')) return state.apiModels.find(m=>m.choice===val)?.label||val.slice(4);
 if (val === '@cloud') {
  const external=state.apiModels.find(m=>m.choice===state.defaultApiModel);
  if(external)return 'Bulut · Etkin ('+external.label+')';
  const cp = state.cloudInfo || {};
  const activeCloud = cp.gemini_model || cp.model || 'Gemini';
  return `Bulut · Etkin (${activeCloud})`;
 }
 if (val.startsWith('cloud:')) return `Bulut · ${val.slice(6)}`;
 if (val.startsWith('shared:')) return state.sharedModels.find(model=>model.choice===val)?.label||'Paylaşılan model';
 if (val.startsWith('local:')) return 'Eski model · Yeni model seçin';
 return val;
}

function populateMailModelSelect(sel, { emptyLabel = 'Otomatik (Bulut)', selectedValue = '' } = {}) {
 if (!sel) return;
 const prevVal = selectedValue !== undefined && selectedValue !== null ? String(selectedValue) : String(sel.value || '');
 sel.replaceChildren();
 sel.append(new Option(emptyLabel, ''));

 const cp = state.cloudInfo || {};
 const cloudReady = Boolean(cp.ready);
 const externalDefault=state.apiModels.find(m=>m.choice===state.defaultApiModel);
 if (cloudReady || externalDefault || prevVal === '@cloud' || prevVal.startsWith('cloud:')) {
  const cloudGroup = document.createElement('optgroup');
  cloudGroup.label = 'Bulut Modelleri (Gemini API)';
  cloudGroup.append(new Option(formatMailModelLabel('@cloud'), '@cloud'));

  const cloudCandidates = [];
  const addCandidate = name => {
   const clean = String(name || '').trim();
   if (clean && !cloudCandidates.includes(clean)) cloudCandidates.push(clean);
  };
  addCandidate(cp.gemini_model);
  (Array.isArray(state.cloudRestModels) && state.cloudRestModels.length ? state.cloudRestModels : DEFAULT_CLOUD_REST_MODELS).forEach(addCandidate);
  Array.from($('cloud-gemini-models-list')?.options || []).forEach(o => addCandidate(o.value));
  cloudCandidates.forEach(name => {
   cloudGroup.append(new Option(`Bulut · ${name}`, `cloud:${name}`));
  });
  sel.append(cloudGroup);
 }

 const externalModels=state.apiModels.filter(model=>model.ready);
 if(externalModels.length){
  const externalGroup=document.createElement('optgroup');
  externalGroup.label='Diğer bulut modelleri';
  externalModels.forEach(model=>externalGroup.append(new Option(model.label,model.choice)));
  sel.append(externalGroup);
 }
 if (state.sharedModels.length) {
  const sharedGroup = document.createElement('optgroup');
  sharedGroup.label = 'Paylaşılan modeller';
  state.sharedModels.forEach(model => {
   sharedGroup.append(new Option(model.label + (model.online ? '' : ' · Çevrimdışı'), model.choice));
  });
  sel.append(sharedGroup);
 }
 if (prevVal && !Array.from(sel.options).some(o => o.value === prevVal)) {
  sel.append(new Option(formatMailModelLabel(prevVal), prevVal));
 }
 sel.value = Array.from(sel.options).some(o => o.value === prevVal) ? prevVal : '';
}

function syncMailModelSelectors() {
 const curChoice = String(mailState.defaultDraftModel || '').trim();
 const draftSel = $('mail-draft-model-select');
 if (draftSel) {
  populateMailModelSelect(draftSel, {
   emptyLabel: 'Otomatik (Bulut)',
   selectedValue: curChoice
  });
 }
 const label = formatMailModelLabel(curChoice);
 const subEl = $('settings-mail-model-sub');
 if (subEl) {
  subEl.textContent = canAccessArchive() ? label : 'Giriş gerektirir';
 }
 const badgeEl = $('mail-model-settings-badge');
 if (badgeEl) {
  if (!curChoice) {
   badgeEl.textContent = 'Otomatik';
   badgeEl.className = 'tag';
  } else if (curChoice === '@cloud' || curChoice.startsWith('cloud:')) {
   badgeEl.textContent = label;
   badgeEl.className = 'tag is-active';
  } else {
   badgeEl.textContent = label;
   badgeEl.className = 'tag ok';
  }
 }
}

function stopActiveGoogleOAuthFlow() {
 const cur = mailState.activeOAuthFlow;
 if (!cur) return;
 mailState.activeOAuthFlow = null;
 if (cur.pollTimer) clearInterval(cur.pollTimer);
 if (cur.onMessage) window.removeEventListener('message', cur.onMessage);
 if (cur.bc) {
  try { cur.bc.close(); } catch {}
 }
}

function renderGoogleOAuthConfig(cfg) {
 const pill = $('mail-google-status-pill');
 const adminPill = $('mail-google-admin-status-pill');
 const settingsSub = $('settings-admin-oauth-sub');
 const uriEl = $('mail-google-redirect-uri');
 const shortcutRow = $('mail-google-admin-shortcut-row');
 const adminCid = $('mail-google-admin-client-id');
 const adminCsec = $('mail-google-admin-client-secret');
 const adminClear = $('mail-google-admin-clear-btn');

 const adminOk = isAdminUser() || Boolean(state.auth?.permissions?.can_manage_users);
 const isReady = Boolean(cfg && cfg.configured);
 const fallbackUri = `${window.location.origin}/api/mail/google/oauth/callback`;
 if (uriEl) uriEl.textContent = (cfg && cfg.recommended_redirect_uri) || fallbackUri;

 if (pill) {
  if (isReady) {
   pill.textContent = 'Hazır';
   pill.className = 'mail-badge is-sent';
  } else {
   pill.textContent = 'Yönetici Kurulumu Bekliyor';
   pill.className = 'mail-badge is-pending';
  }
 }

 if (adminPill) {
  if (isReady) {
   const srcLbl = cfg.source === 'env' ? 'Ortam Değişkeni' : 'Kurumsal Kimlik';
   adminPill.textContent = `Hazır · ${srcLbl}`;
   adminPill.className = 'mail-badge is-sent';
  } else {
   adminPill.textContent = 'Kurulum Bekleniyor';
   adminPill.className = 'mail-badge is-pending';
  }
 }

 if (settingsSub) {
  settingsSub.textContent = isReady
   ? `Yalnızca Yönetici · Yapılandırıldı (${(cfg && cfg.client_id_masked) || 'OAuth2'})`
   : 'Yalnızca Yönetici · OAuth2 Client ID & Secret';
 }

 if (shortcutRow) shortcutRow.hidden = !adminOk;
 if (adminCid) {
  adminCid.placeholder = (isReady && cfg.client_id_masked)
   ? `Kayıtlı (${cfg.client_id_masked}) — yeni Client ID yazabilirsiniz`
   : '123456-abc.apps.googleusercontent.com';
 }
 if (adminCsec) {
  adminCsec.placeholder = isReady
   ? 'Mevcut Client Secret bilgisini korumak için boş bırakın'
   : 'GOCSPX-...';
 }
 if (adminClear) {
  adminClear.hidden = !(adminOk && isReady && cfg.source === 'admin');
 }
}

function stopMailAutoRefresh() {
 if (mailState.autoRefreshTimer) {
  clearInterval(mailState.autoRefreshTimer);
  mailState.autoRefreshTimer = null;
 }
}

function resetMailAssistantState() {
 resetMailSenderExclusions();
 stopActiveGoogleOAuthFlow();
 stopMailAutoRefresh();
 mailState.activeTab = 'drafts';
 mailState.overview = null;
 mailState.accounts = [];
 mailState.drafts = [];
 mailState.tenders = [];
 mailState.tenderSummary = null;
 mailState.messages = [];
 mailState.searchResults = null;
 mailState.googleOAuth = null;
 mailState.defaultDraftModel = '';
 mailState.busy = false;
 renderMailOverview({ account_count: 0, total_messages: 0, vectorized_messages: 0, pending_drafts: 0, auto_sent_count: 0, tender_active_count: 0, tender_urgent_count: 0 });
 populateMailAccountSelectFilters([]);
 if ($('mail-draft-model-select')) $('mail-draft-model-select').value = '';
 setMailModelSettingsFeedback('');
 syncMailModelSelectors();
 if ($('mail-drafts-list')) $('mail-drafts-list').replaceChildren();
 if ($('mail-tenders-list')) $('mail-tenders-list').replaceChildren();
 if ($('mail-tenders-summary')) { $('mail-tenders-summary').replaceChildren(); $('mail-tenders-summary').hidden = true; }
 if ($('mail-tender-urgent-banner')) { $('mail-tender-urgent-banner').replaceChildren(); $('mail-tender-urgent-banner').hidden = true; }
 if ($('mail-auto-sync-pill')) { $('mail-auto-sync-pill').textContent = ''; $('mail-auto-sync-pill').hidden = true; }
 if ($('mail-messages-list')) $('mail-messages-list').replaceChildren();
 if ($('mail-accounts-list')) $('mail-accounts-list').replaceChildren();
 if ($('mail-memory-query')) $('mail-memory-query').value = '';
 if ($('mail-memory-clear-btn')) $('mail-memory-clear-btn').hidden = true;
 $('mail-history-folder-filter').hidden = false;
 $('mail-history-folder-filter').selectedIndex = 0;
 $('mail-drafts-status-filter').selectedIndex = 0;
 if ($('mail-tenders-status-filter')) $('mail-tenders-status-filter').selectedIndex = 0;
 if ($('mail-google-login-hint')) $('mail-google-login-hint').value = '';
 $('mail-google-mode').selectedIndex = 0;
 $('mail-google-options').open = false;
 $('mail-google-auto-warning').hidden = true;
 if ($('mail-google-admin-client-id')) $('mail-google-admin-client-id').value = '';
 if ($('mail-google-admin-client-secret')) $('mail-google-admin-client-secret').value = '';
 if ($('mail-google-popup-fallback')) $('mail-google-popup-fallback').hidden = true;
 setInlineFeedback($('mail-google-feedback'), '');
 setInlineFeedback($('mail-google-admin-feedback'), '');
 setInlineFeedback($('mail-global-feedback'), '');
 renderGoogleOAuthConfig(null);
 resetMailAccountForm();
 switchMailTab('drafts');
}

const mailProviderLabels = {
 gmail_app: 'Gmail (Uygulama Şifresi)',
 google_workspace_oauth: 'Google Workspace / Gmail',
 imap_smtp: 'Özel posta sunucusu'
};

const mailTriageLabels = {
 new: 'Yeni',
 historical: 'Geçmiş Bellek',
 sent_archive: 'Gönderilen Arşiv',
 skipped_noreply: 'Otomatik / Yanıtsız',
 skipped_sender_excluded: 'Taslak engeli',
 skipped_no_reply_needed: 'Yanıt Gerekmiyor',
 skipped_colleague_addressed: 'Başka Üyeye Yönelik',
 skipped_colleague_thread: 'Üye Yanıtlamış',
 skipped_shared_forward: 'Ortak Yönlendirme',
 skipped_colleague_handled: 'Başka Hesap Taslakladı',
 awaiting_attachment_review: 'Ek incelemesi bekliyor',
 model_unavailable: 'Model yanıtı bekliyor',
 draft_needs_review: 'Taslak kontrolü gerekiyor',
 queued_for_approval: 'Tekrar taranacak',
 draft_created: 'Taslak Hazır',
 replied: 'Yanıtlandı',
 colleague_replied: 'Ekip Üyesi Yanıtladı',
 auto_replied: 'Otomatik Yanıtlandı',
 ignored: 'Reddedildi',
 error: 'Hata'
};

const mailDraftStatusLabels = {
 pending_approval: 'Onay Bekliyor',
 approved_sent: 'Onaylandı ve Gönderildi',
 auto_sent: 'Otomatik Gönderildi',
 superseded_colleague: 'Ekip Üyesi Yanıtladı',
 failed: 'Gönderim Hatası'
};

const mailUrgencyLabels = {
 high: 'Yüksek Öncelik',
 normal: 'Normal Öncelik',
 low: 'Düşük Öncelik'
};

function isMailSharedAddressHint(emailStr) {
 const clean = String(emailStr || '').trim().toLowerCase();
 return /^(info|iletisim|destek|ofis|sekreterya|satis|genel|ik|muhasebe)@/i.test(clean);
}

function updateMailSharedForwardControl() {
 const sharedEl = $('mail-acc-is-shared');
 const ignoreEl = $('mail-acc-ignore-shared-forwards');
 const ignoreWrap = $('mail-acc-ignore-shared-wrap');
 const isShared = Boolean(sharedEl?.checked);
 if (ignoreEl) {
  ignoreEl.disabled = isShared;
  if (isShared) ignoreEl.checked = false;
 }
 if (ignoreWrap) ignoreWrap.hidden = isShared;
}

function switchMailTab(tabName) {
 const valid = ['drafts', 'tenders', 'history', 'accounts'].includes(tabName) ? tabName : 'drafts';
 mailState.activeTab = valid;
 const map = {
  drafts: { btn: $('mail-tab-drafts-btn'), panel: $('mail-panel-drafts') },
  tenders: { btn: $('mail-tab-tenders-btn'), panel: $('mail-panel-tenders') },
  history: { btn: $('mail-tab-history-btn'), panel: $('mail-panel-history') },
  accounts: { btn: $('mail-tab-accounts-btn'), panel: $('mail-panel-accounts') }
 };
 Object.entries(map).forEach(([key, pair]) => {
  const isAct = key === valid;
  if (pair.btn) {
   pair.btn.classList.toggle('is-active', isAct);
   pair.btn.tabIndex = isAct ? 0 : -1;
   pair.btn.setAttribute('aria-selected', isAct ? 'true' : 'false');
  }
  if (pair.panel) pair.panel.hidden = !isAct;
 });
}

function updateMailProviderFields() {
 const provSel = $('mail-acc-provider');
 const oauthOpt = $('mail-acc-provider-oauth-opt');
 const adminOk = isAdminUser() || Boolean(state.auth?.permissions?.can_manage_users);
 const editingExisting = Boolean(($('mail-acc-id')?.value || '').trim());
 let prov = provSel?.value || 'gmail_app';
 const allowOauthOpt = adminOk || (editingExisting && prov === 'google_workspace_oauth');
 if (oauthOpt) oauthOpt.hidden = !allowOauthOpt;
 if (!allowOauthOpt && prov === 'google_workspace_oauth' && provSel) {
  provSel.value = 'gmail_app';
  prov = 'gmail_app';
 }
 const pwGrp = $('mail-acc-password-group');
 const imapGrp = $('mail-acc-imap-group');
 const oauthGrp = $('mail-acc-oauth-group');
 const modeSel = $('mail-acc-mode');
 const autoWarn = $('mail-acc-auto-warning');
 if (pwGrp) pwGrp.hidden = prov === 'google_workspace_oauth';
 if (imapGrp) imapGrp.hidden = prov !== 'imap_smtp';
 if (oauthGrp) oauthGrp.hidden = !adminOk || prov !== 'google_workspace_oauth';
 if (autoWarn && modeSel) autoWarn.hidden = modeSel.value !== 'auto_reply';
 updateMailSharedForwardControl();
}

function resetMailAccountForm() {
 const form = $('mail-account-form');
 if (form) form.reset();
 const idEl = $('mail-acc-id');
 if (idEl) idEl.value = '';
 const sharedEl = $('mail-acc-is-shared');
 if (sharedEl) {
  sharedEl.checked = false;
  delete sharedEl.dataset.userTouched;
 }
 const ignoreEl = $('mail-acc-ignore-shared-forwards');
 if (ignoreEl) ignoreEl.checked = true;
 const fwdEl = $('mail-acc-shared-forwards');
 if (fwdEl) fwdEl.value = '';
 const titleEl = $('mail-account-form-title');
 if (titleEl) titleEl.textContent = 'Hesap bilgileri';
 $('mail-manual-summary').textContent = 'Elle bağla';
 $('mail-manual-connect').open = false;
 $('mail-account-sync-options').open = false;
 const resetBtn = $('mail-account-reset-btn');
 if (resetBtn) resetBtn.hidden = true;
 const saveBtn = $('mail-account-save-btn');
 if (saveBtn) saveBtn.textContent = 'Hesabı Kaydet';
 const pwEl = $('mail-acc-password');
 if (pwEl) pwEl.placeholder = 'Gmail 16 haneli uygulama şifresi veya IMAP parolası';
 setInlineFeedback($('mail-account-feedback'), '');
 updateMailProviderFields();
}

function populateMailAccountSelectFilters(accounts) {
 const selectors = [$('mail-drafts-account-filter'), $('mail-tenders-account-filter'), $('mail-history-account-filter')];
 selectors.forEach(sel => {
  if (!sel) return;
  const curVal = sel.value;
  sel.replaceChildren();
  const allOpt = document.createElement('option');
  allOpt.value = '';
  allOpt.textContent = 'Tüm hesaplar';
  sel.append(allOpt);
  accounts.forEach(acc => {
   const opt = document.createElement('option');
   opt.value = acc.id;
   opt.textContent = acc.display_name ? `${acc.display_name} (${acc.email_address})` : acc.email_address;
   sel.append(opt);
  });
  if (accounts.some(a => a.id === curVal)) sel.value = curVal;
 });
}

function renderMailOverview(ov) {
 if (!ov) return;
 const setTxt = (id, v) => { const el = $(id); if (el) el.textContent = number(v || 0); };
 setTxt('mail-kpi-accounts', ov.account_count);
 setTxt('mail-kpi-messages', ov.total_messages);
 setTxt('mail-kpi-pending', ov.pending_drafts);
 setTxt('mail-kpi-tenders', ov.tender_active_count);
 const hasAccounts = Number(ov.account_count) > 0;
 $('mail-setup-btn').hidden = hasAccounts;
 $('mail-sync-all-btn').hidden = !hasAccounts;
 const pill = $('mail-tab-pending-pill');
 if (pill) {
  const pend = Number(ov.pending_drafts || 0);
  pill.textContent = number(pend);
  pill.hidden = pend <= 0;
 }
 const tPill = $('mail-tab-tenders-pill');
 if (tPill) {
  const actTenders = Number(ov.tender_active_count || 0);
  const urgTenders = Number(ov.tender_urgent_count || 0);
  tPill.textContent = number(actTenders);
  tPill.hidden = actTenders <= 0;
  tPill.classList.toggle('is-urgent', urgTenders > 0);
 }
 const syncPill = $('mail-auto-sync-pill');
 if (syncPill) {
  const activeAcc = Number(ov.active_accounts || 0);
  if (activeAcc <= 0) {
   syncPill.hidden = true;
   syncPill.textContent = '';
   syncPill.className = 'mail-auto-sync-pill';
  } else if (ov.worker_running) {
   const sec = Math.max(30, Math.round(Number(ov.min_poll_interval_sec || 120)));
   syncPill.hidden = false;
   syncPill.className = 'mail-auto-sync-pill is-running';
   syncPill.textContent = `Otomatik tarama aktif · ${sec} sn`;
   syncPill.title = ov.latest_sync_at ? `Son tarama: ${formatShortTime(ov.latest_sync_at)}` : 'Arka plan e-posta taraması etkin';
  } else {
   syncPill.hidden = false;
   syncPill.className = 'mail-auto-sync-pill is-idle';
   syncPill.textContent = 'Otomatik tarama beklemede';
   syncPill.title = 'Arka plan izleme işçisi şu anda beklemede';
  }
 }
}

function makeMailBadge(text, variantClass = '') {
 const sp = document.createElement('span');
 sp.className = 'mail-badge' + (variantClass ? ' ' + variantClass : '');
 sp.textContent = text;
 return sp;
}

function makeMailDisclosure(label, className) {
 const details = document.createElement('details');
 details.className = className;
 const summary = document.createElement('summary');
 summary.textContent = label;
 details.append(summary);
 return details;
}

function renderMailEmpty(host, title, message, offerSetup = false) {
 const empty = document.createElement('div');
 empty.className = 'mail-empty';
 const icon = document.querySelector('[data-panel="mail"] .mail-hero-icon')?.cloneNode(true);
 if (icon) empty.append(icon);
 const heading = document.createElement('strong');
 heading.textContent = title;
 const text = document.createElement('p');
 text.textContent = message;
 empty.append(heading, text);
 if (offerSetup) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'button secondary';
  button.textContent = 'Hesap bağla';
  button.addEventListener('click', () => goToMailTab('accounts'));
  empty.append(button);
 }
 host.append(empty);
}

function goToMailTab(tab) {
 switchMailTab(tab);
 $('mail-tab-' + tab + '-btn')?.focus();
}

function readFileAsBase64(file) {
 return new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => {
   const res = String(reader.result || '');
   const idx = res.indexOf(',');
   resolve(idx >= 0 ? res.slice(idx + 1) : res);
  };
  reader.onerror = () => reject(new Error('Dosya okunamadı.'));
  reader.readAsDataURL(file);
 });
}

const mailAttachmentSourceLabels = {
 archive: 'Arşiv',
 ai_generated: 'Yapay Zeka Üretti',
 user_generated: 'Üretilen Dosya',
 upload: 'Kullanıcı Ekledi'
};

function mailResourceStatusMeta(status) {
 const st = String(status || '').toLowerCase();
 if (st === 'ok') return { text: 'İncelendi', cls: 'is-sent' };
 if (st === 'partial') return { text: 'Kısmen Okundu', cls: 'is-pending' };
 if (st === 'requires_auth') return { text: 'Yetki / Paylaşım Gerekli', cls: 'is-danger' };
 if (st === 'requires_review') return { text: 'Gizli / Onay Gerekli', cls: 'is-pending' };
 if (st === 'skipped') return { text: 'Atlandı', cls: '' };
 if (st === 'error') return { text: 'Okunamadı', cls: 'is-danger' };
 return { text: st || 'Bekliyor', cls: '' };
}

function buildMailResourceInsightsNode(item, { onInspect = null } = {}) {
 const rawAtts = Array.isArray(item?.attachments) ? item.attachments : [];
 const attInsights = Array.isArray(item?.attachment_insights) ? item.attachment_insights : [];
 const linkInsights = Array.isArray(item?.link_insights) ? item.link_insights : [];
 const detectedLinks = Array.isArray(item?.detected_links) ? item.detected_links : [];
 if (!rawAtts.length && !attInsights.length && !linkInsights.length && !detectedLinks.length && !onInspect) {
  return null;
 }

 const box = document.createElement('div');
 box.className = 'mail-resources-box';

 const hdr = document.createElement('div');
 hdr.className = 'mail-resources-head';
 const title = document.createElement('span');
 title.className = 'mail-tender-col-label';
 title.textContent = 'Gelen Ekler ve Bağlantılar';
 hdr.append(title);

 if (onInspect && item?.id) {
  const inspectBtn = document.createElement('button');
  inspectBtn.type = 'button';
  inspectBtn.className = 'button secondary small-cta mail-inspect-btn';
  inspectBtn.textContent = (attInsights.length || linkInsights.length) ? 'Ek ve Bağlantıları Yeniden İncele' : 'Ek ve Bağlantıları İncele';
  inspectBtn.addEventListener('click', () => onInspect(inspectBtn));
  hdr.append(inspectBtn);
 }
 box.append(hdr);

 if (attInsights.length || rawAtts.length) {
  const list = document.createElement('div');
  list.className = 'mail-resources-list';
  const rows = attInsights.length
   ? attInsights
   : rawAtts.map(a => ({
      filename: a.filename || 'ek',
      size_bytes: a.size_bytes || a.size || 0,
      status: a.truncated ? 'skipped' : 'pending'
     }));
  rows.forEach(a => {
   const row = document.createElement('div');
   row.className = 'mail-resource-item';
   const top = document.createElement('div');
   top.className = 'mail-resource-top';
   const nm = document.createElement('strong');
   nm.textContent = a.filename || 'ek';
   const metaRow = document.createElement('div');
   metaRow.className = 'mail-badges-row';
   if (a.size_bytes) metaRow.append(makeMailBadge(formatFileSizeTr(a.size_bytes)));
   if (a.status && a.status !== 'pending') {
    const st = mailResourceStatusMeta(a.status);
    metaRow.append(makeMailBadge(st.text, st.cls));
   }
   top.append(nm, metaRow);
   row.append(top);
   if (a.summary || a.excerpt || a.error) {
    const sum = document.createElement('p');
    sum.className = 'mail-resource-summary';
    sum.textContent = a.summary || a.error || a.excerpt || '';
    row.append(sum);
   }
   list.append(row);
  });
  box.append(list);
 }

 const mergedLinks = linkInsights.length
  ? linkInsights
  : detectedLinks.map(u => ({ url: u, provider_label: 'Bağlantı', status: 'pending' }));
 if (mergedLinks.length) {
  const list = document.createElement('div');
  list.className = 'mail-resources-list';
  mergedLinks.forEach(lk => {
   const url = String(lk.url || '').trim();
   if (!url) return;
   const row = document.createElement('div');
   row.className = 'mail-resource-item';
   const top = document.createElement('div');
   top.className = 'mail-resource-top';
   if (/^https?:\/\//i.test(url)) {
    const a = document.createElement('a');
    a.className = 'mail-resource-link';
    a.href = url;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    a.textContent = lk.title || url;
    top.append(a);
   } else {
    const sp = document.createElement('span');
    sp.textContent = lk.title || url;
    top.append(sp);
   }
   const metaRow = document.createElement('div');
   metaRow.className = 'mail-badges-row';
   if (lk.provider_label || lk.provider) metaRow.append(makeMailBadge(lk.provider_label || lk.provider, 'is-auto'));
   if (lk.status && lk.status !== 'pending') {
    const st = mailResourceStatusMeta(lk.status);
    metaRow.append(makeMailBadge(st.text, st.cls));
   }
   top.append(metaRow);
   row.append(top);
   if (lk.summary || lk.error || lk.excerpt) {
    const sum = document.createElement('p');
    sum.className = 'mail-resource-summary';
    sum.textContent = lk.summary || lk.error || lk.excerpt || '';
    row.append(sum);
   }
   list.append(row);
  });
  box.append(list);
 }

 if (!rawAtts.length && !attInsights.length && !mergedLinks.length) {
  const emptyNote = document.createElement('p');
  emptyNote.className = 'mail-style-empty-note';
  emptyNote.textContent = 'Bu iletide dosya eki veya harici bağlantı bulunmuyor.';
  box.append(emptyNote);
 }

 return box;
}

function renderMailDrafts(drafts) {
 const host = $('mail-drafts-list');
 if (!host) return;
 const expanded = new Set(Array.from(host.querySelectorAll('details[open][data-draft]'), row => row.dataset.draft));
 host.replaceChildren();
 if (!Array.isArray(drafts) || !drafts.length) {
  if (mailState.accounts.length) {
   renderMailEmpty(host, 'Bu seçimde taslak yok', 'Başka bir durum seçebilir veya yeni iletiler için hesaplarınızı tarayabilirsiniz.');
  } else {
   renderMailEmpty(host, 'İlk hesabınızı bağlayın', 'Yazışmalarınız tarandığında asistanın hazırladığı yanıtlar burada görünür.', true);
  }
  return;
 }

 drafts.forEach(d => {
  const card = document.createElement('details');
  card.className = 'mail-item mail-draft-card';
  card.dataset.draft = d.id;
  card.open = expanded.has(String(d.id));

  const head = document.createElement('summary');
  head.className = 'mail-card-head';
  const content = document.createElement('div');
  content.className = 'mail-card-content';

  const titleGroup = document.createElement('div');
  titleGroup.className = 'mail-card-title-group';
  const titleRow = document.createElement('div');
  titleRow.className = 'mail-card-title-row';
  const subjStrong = document.createElement('strong');
  subjStrong.textContent = d.subject || '(Konusuz)';
  titleRow.append(subjStrong);
  const subMeta = document.createElement('span');
  subMeta.className = 'admin-row-sub';
  const accLbl = d.account_email ? `Hesap: ${d.account_email}` : '';
  const timeLbl = d.updated_at ? formatShortTime(d.updated_at) : '';
  const mdlLbl = d.model_used ? `Model: ${d.model_used}` : '';
  subMeta.textContent = [accLbl, `Alıcı: ${d.recipient_email}`, mdlLbl, timeLbl].filter(Boolean).join(' · ');
  titleGroup.append(titleRow, subMeta);

  const draftAtts = Array.isArray(d.attachments) ? d.attachments : [];
  const hasReviewAtt = draftAtts.some(a => Boolean(a.requires_review) || a.confidentiality === 'CONFIDENTIAL');

  const badges = document.createElement('div');
  badges.className = 'mail-badges-row';
  const stClass = d.status === 'pending_approval' ? 'is-pending' : (d.status === 'auto_sent' ? 'is-auto' : (d.status === 'failed' ? 'is-danger' : 'is-sent'));
  const statusBadge = makeMailBadge(mailDraftStatusLabels[d.status] || d.status, stClass);
  badges.append(statusBadge);
  if (draftAtts.length) {
   badges.append(makeMailBadge(`${number(draftAtts.length)} ek`, hasReviewAtt ? 'is-danger' : 'is-auto'));
  }
  if (d.account_is_shared) badges.append(makeMailBadge('Ortak Hesap', 'is-auto'));
  if (d.urgency === 'high') badges.append(makeMailBadge(mailUrgencyLabels.high, 'is-pending'));
  const preview = document.createElement('span');
  preview.className = 'mail-preview';
  preview.textContent = (d.body_text || '').trim().replace(/\s+/g, ' ');
  if (preview.textContent) titleGroup.append(preview);
  head.append(titleGroup, badges);
  card.append(head, content);

  const context = makeMailDisclosure('Gelen ileti ve asistanın kaynakları', 'mail-options mail-context');
  const modelInfo = document.createElement('p');
  modelInfo.className = 'muted small';
  modelInfo.textContent = [
   d.urgency && (mailUrgencyLabels[d.urgency] || d.urgency),
   'Güven %' + Math.round(Number(d.confidence || 0) * 100),
   d.model_used
  ].filter(Boolean).join(' · ');
  context.append(modelInfo);

  if (d.source_message && (d.source_message.subject || d.source_message.body_text)) {
   const origBox = document.createElement('div');
   origBox.className = 'mail-orig-box';
   const origMeta = document.createElement('div');
   origMeta.className = 'mail-orig-meta';
   const fromStr = d.source_message.sender_name
    ? `${d.source_message.sender_name} <${d.source_message.sender_email}>`
    : (d.source_message.sender_email || 'Bilinmeyen gönderici');
   origMeta.textContent = `Gelen E-posta · ${fromStr} · ${d.source_message.subject || ''}`;
   const origBody = document.createElement('div');
   origBody.className = 'mail-orig-body';
   origBody.textContent = d.source_message.body_text || d.source_message.snippet || '';
   origBox.append(origMeta, origBody);
   context.append(origBox);
  }

  if (d.source_message) {
   const srcResources = buildMailResourceInsightsNode(d.source_message);
   if (srcResources) context.append(srcResources);
  }

  if (d.reasoning) {
   const reasonBox = document.createElement('div');
   reasonBox.className = 'mail-reason-box';
   const rLbl = document.createElement('strong');
   rLbl.textContent = 'Asistan Kararı: ';
   reasonBox.append(rLbl, document.createTextNode(d.reasoning));
   context.append(reasonBox);
  }

  if (Array.isArray(d.sources) && d.sources.length) {
   const srcRow = document.createElement('div');
   srcRow.className = 'mail-sources-row';
   d.sources.forEach(s => {
    const chip = document.createElement('span');
    chip.className = 'mail-source-chip';
    if (s.kind === 'archive') {
     const pg = s.page_number ? ` s.${s.page_number}` : '';
     chip.textContent = `Arşiv: ${s.title}${pg}`;
    } else {
     const dir = s.folder_role === 'sent' ? 'Gönderilen Mail' : 'Gelen Mail';
     chip.textContent = `${dir}: ${s.title || s.sender_email || ''}`;
    }
    chip.title = s.snippet || '';
    srcRow.append(chip);
   });
   context.append(srcRow);
  }

  if (d.error_message) {
   const errBox = document.createElement('div');
   errBox.className = 'auth-feedback is-error';
   errBox.textContent = `Gönderim hatası: ${d.error_message}`;
   content.append(errBox);
  }

  const editable = d.status === 'pending_approval' || d.status === 'failed';
  if (editable) {
   const editor = document.createElement('div');
   editor.className = 'mail-draft-editor';

   const fields = document.createElement('div');
   fields.className = 'mail-draft-fields';

   const toWrap = document.createElement('div');
   const toLbl = document.createElement('label');
   toLbl.textContent = 'Alıcı';
   const toInput = document.createElement('input');
   toInput.id = 'mail-draft-' + d.id + '-toInput';
   toLbl.htmlFor = toInput.id;
   toInput.type = 'email';
   toInput.value = d.recipient_email || '';
   toWrap.append(toLbl, toInput);

   const ccWrap = document.createElement('div');
   const ccLbl = document.createElement('label');
   ccLbl.textContent = 'Bilgi (CC, virgülle ayırın)';
   const ccInput = document.createElement('input');
   ccInput.id = 'mail-draft-' + d.id + '-ccInput';
   ccLbl.htmlFor = ccInput.id;
   ccInput.type = 'text';
   ccInput.placeholder = 'istege.bagli@istanbulzemin.com';
   ccInput.value = Array.isArray(d.cc_emails) ? d.cc_emails.join(', ') : '';
   ccWrap.append(ccLbl, ccInput);

   const subjWrap = document.createElement('div');
   subjWrap.className = 'mail-draft-subject-wrap';
   const subjLbl = document.createElement('label');
   subjLbl.textContent = 'Konu';
   const subjInput = document.createElement('input');
   subjInput.id = 'mail-draft-' + d.id + '-subjInput';
   subjLbl.htmlFor = subjInput.id;
   subjInput.type = 'text';
   subjInput.value = d.subject || '';
   subjWrap.append(subjLbl, subjInput);

   fields.append(toWrap, ccWrap, subjWrap);
   editor.append(fields);

   const bodyHead = document.createElement('div');
   bodyHead.className = 'mail-draft-body-head';
   const bodyLbl = document.createElement('label');
   bodyLbl.textContent = 'Yanıt';
   const bodyArea = document.createElement('textarea');
   bodyArea.id = 'mail-draft-' + d.id + '-bodyArea';
   bodyLbl.htmlFor = bodyArea.id;
   bodyArea.className = 'mail-draft-textarea';
   bodyArea.value = d.body_text || '';
   const voiceTools = document.createElement('div');
   voiceTools.className = 'mail-draft-voice-tools';
   const micDraftBtn = document.createElement('button');
   micDraftBtn.type = 'button';
   micDraftBtn.className = 'mail-draft-voice-btn';
   micDraftBtn.textContent = 'Sesle yaz';
   micDraftBtn.title = 'Mikrofon ile taslak metnini yazdır';
   micDraftBtn.addEventListener('click', () => {
    if (typeof toggleVoiceDictationForTarget === 'function') {
     toggleVoiceDictationForTarget(bodyArea, { button: micDraftBtn });
    }
   });
   const speakDraftBtn = document.createElement('button');
   speakDraftBtn.type = 'button';
   speakDraftBtn.className = 'mail-draft-voice-btn';
   speakDraftBtn.dataset.voiceLabel = '1';
   speakDraftBtn.dataset.idleLabel = 'Sesli oku';
   speakDraftBtn.textContent = 'Sesli oku';
   speakDraftBtn.title = 'Taslak yanıtı sesli dinle';
   speakDraftBtn.addEventListener('click', () => {
    if (typeof voiceToggleSpeak === 'function') {
     voiceToggleSpeak(bodyArea.value, speakDraftBtn);
    }
   });
   voiceTools.append(micDraftBtn, speakDraftBtn);
   bodyHead.append(bodyLbl, voiceTools);
   const bodyField = document.createElement('div');
   bodyField.append(bodyHead, bodyArea);
   editor.append(bodyField);

   const cardFeedback = document.createElement('div');
   cardFeedback.className = 'auth-feedback';
   cardFeedback.setAttribute('role', 'status');
   cardFeedback.setAttribute('aria-live', 'polite');
   cardFeedback.hidden = true;

   // Eklenecek Dosyalar (Taslak Ekleri)
   const attBox = document.createElement('div');
   attBox.className = 'mail-draft-attachments-box';

   const attHdr = document.createElement('div');
   attHdr.className = 'mail-draft-att-head';
   const attTitle = document.createElement('span');
   attTitle.className = 'mail-tender-col-label';
   attTitle.textContent = `Eklenecek Dosyalar (${number(draftAtts.length)})`;
   attHdr.append(attTitle);
   if (hasReviewAtt) {
    attHdr.append(makeMailBadge('Gizli belge içeriyor — göndermeden önce kontrol edin', 'is-danger'));
   }
   attBox.append(attHdr);

   if (draftAtts.length) {
    const attList = document.createElement('div');
    attList.className = 'mail-draft-att-list';
    draftAtts.forEach(att => {
     const item = document.createElement('div');
     item.className = 'mail-draft-att-item' + ((att.requires_review || att.confidentiality === 'CONFIDENTIAL') ? ' is-review' : '');

     const left = document.createElement('div');
     left.className = 'mail-draft-att-info';
     const topLine = document.createElement('div');
     topLine.className = 'mail-badges-row';
     const extB = makeMailBadge(formatFileExtBadge(att.filename), 'is-auto');
     const fnStrong = document.createElement('strong');
     fnStrong.textContent = att.filename || 'dosya';
     topLine.append(extB, fnStrong);
     if (att.size_bytes) topLine.append(makeMailBadge(formatFileSizeTr(att.size_bytes)));
     if (att.source) topLine.append(makeMailBadge(mailAttachmentSourceLabels[att.source] || att.source));
     if (att.requires_review || att.confidentiality === 'CONFIDENTIAL') {
      topLine.append(makeMailBadge('Gizli / Onay Gerekli', 'is-danger'));
     }
     left.append(topLine);
     if (att.reason) {
      const rsn = document.createElement('p');
      rsn.className = 'mail-style-empty-note';
      rsn.textContent = att.reason;
      left.append(rsn);
     }

     const right = document.createElement('div');
     right.className = 'mail-draft-att-actions';
     if (att.download_url) {
      const dlLink = document.createElement('a');
      dlLink.className = 'button secondary small-cta';
      dlLink.href = att.download_url;
      dlLink.target = '_blank';
      dlLink.rel = 'noopener';
      dlLink.textContent = 'İndir';
      right.append(dlLink);
     }
     const rmAttBtn = document.createElement('button');
     rmAttBtn.type = 'button';
     rmAttBtn.className = 'button secondary danger-ghost small-cta';
     rmAttBtn.textContent = 'Kaldır';
     rmAttBtn.addEventListener('click', async () => {
      rmAttBtn.disabled = true;
      try {
       await api(`/api/mail/drafts/${encodeURIComponent(d.id)}/attachments/${encodeURIComponent(att.id)}`, undefined, 'DELETE');
       setInlineFeedback($('mail-global-feedback'), `${att.filename} taslaktan kaldırıldı.`, 'ok');
       await refreshMailAssistant();
      } catch (err) {
       setInlineFeedback(cardFeedback, err.message || 'Ek kaldırılamadı.', 'error');
       rmAttBtn.disabled = false;
      }
     });
     right.append(rmAttBtn);

     item.append(left, right);
     attList.append(item);
    });
    attBox.append(attList);
   } else {
    const noAtt = document.createElement('p');
    noAtt.className = 'mail-style-empty-note';
    noAtt.textContent = 'Bu taslağa henüz ek dosya eklenmedi.';
    attBox.append(noAtt);
   }

   const attToolbar = document.createElement('div');
   attToolbar.className = 'mail-draft-att-toolbar';

   const fileIn = document.createElement('input');
   fileIn.type = 'file';
   fileIn.hidden = true;
   fileIn.multiple = true;
   const uploadBtn = document.createElement('button');
   uploadBtn.type = 'button';
   uploadBtn.className = 'button secondary small-cta mail-draft-upload-btn';
   uploadBtn.textContent = 'Bilgisayardan Dosya Ekle';
   uploadBtn.addEventListener('click', () => fileIn.click());
   fileIn.addEventListener('change', async () => {
    const picked = Array.from(fileIn.files || []);
    fileIn.value = '';
    if (!picked.length) return;
    uploadBtn.disabled = true;
    uploadBtn.textContent = 'Yükleniyor…';
    setInlineFeedback(cardFeedback, '');
    try {
     for (const f of picked) {
      const b64 = await readFileAsBase64(f);
      await api(`/api/mail/drafts/${encodeURIComponent(d.id)}/attachments/upload`, {
       file_name: f.name || 'ek',
       content_base64: b64,
       mime_type: f.type || ''
      });
     }
     setInlineFeedback($('mail-global-feedback'), `${number(picked.length)} dosya taslağa eklendi.`, 'ok');
     await refreshMailAssistant();
    } catch (err) {
     setInlineFeedback(cardFeedback, err.message || 'Dosya taslağa eklenemedi.', 'error');
    } finally {
     uploadBtn.disabled = false;
     uploadBtn.textContent = 'Bilgisayardan Dosya Ekle';
    }
   });

   const archToggleBtn = document.createElement('button');
   archToggleBtn.type = 'button';
   archToggleBtn.className = 'button secondary small-cta mail-draft-arch-toggle';
   archToggleBtn.textContent = 'Arşivden Belge Ekle';

   const genToggleBtn = document.createElement('button');
   genToggleBtn.type = 'button';
   genToggleBtn.className = 'button secondary small-cta mail-draft-gen-toggle';
   genToggleBtn.textContent = 'Yeni Dosya Oluştur';

   attToolbar.append(fileIn, uploadBtn, archToggleBtn, genToggleBtn);
   attBox.append(attToolbar);

   // Arşivden Belge Seçici
   const archPicker = document.createElement('div');
   archPicker.className = 'mail-draft-subpanel';
   archPicker.hidden = true;
   const archRow = document.createElement('div');
   archRow.className = 'mail-style-ai-row';
   const archQ = document.createElement('input');
   archQ.type = 'text';
   archQ.className = 'mail-style-ai-input';
   archQ.placeholder = 'Belge adı, proje kodu veya anahtar kelime yazın…';
   const archSearchBtn = document.createElement('button');
   archSearchBtn.type = 'button';
   archSearchBtn.className = 'button secondary small-cta';
   archSearchBtn.textContent = 'Ara';
   archRow.append(archQ, archSearchBtn);
   const archResultsHost = document.createElement('div');
   archResultsHost.className = 'mail-draft-att-list';

   const runArchiveSearch = async () => {
    archSearchBtn.disabled = true;
    archSearchBtn.textContent = 'Aranıyor…';
    archResultsHost.replaceChildren();
    try {
     const qs = new URLSearchParams({ q: archQ.value.trim(), limit: '15' });
     const hits = await api(`/api/mail/archive-search?${qs.toString()}`);
     const items = Array.isArray(hits) ? hits : [];
     if (!items.length) {
      const empty = document.createElement('p');
      empty.className = 'mail-style-empty-note';
      empty.textContent = 'Eşleşen arşiv belgesi bulunamadı.';
      archResultsHost.append(empty);
      return;
     }
     items.forEach(h => {
      const row = document.createElement('div');
      row.className = 'mail-draft-att-item';
      const info = document.createElement('div');
      info.className = 'mail-draft-att-info';
      const ttl = document.createElement('strong');
      ttl.textContent = h.file_name || h.title || `Belge #${h.doc_id}`;
      const sub = document.createElement('span');
      sub.className = 'admin-row-sub';
      sub.textContent = [h.relative_path, h.category, h.confidentiality === 'CONFIDENTIAL' ? 'Gizli' : ''].filter(Boolean).join(' · ');
      info.append(ttl, sub);

      const addBtn = document.createElement('button');
      addBtn.type = 'button';
      addBtn.className = 'button mail-primary small-cta';
      addBtn.textContent = 'Taslağa Ekle';
      addBtn.addEventListener('click', async () => {
       addBtn.disabled = true;
       try {
        await api(`/api/mail/drafts/${encodeURIComponent(d.id)}/attachments/archive`, {
         doc_id: h.doc_id,
         external_filename: h.file_name || ''
        });
        setInlineFeedback($('mail-global-feedback'), `${h.file_name || 'Arşiv belgesi'} taslağa eklendi.`, 'ok');
        await refreshMailAssistant();
       } catch (err) {
        setInlineFeedback(cardFeedback, err.message || 'Arşiv belgesi eklenemedi.', 'error');
        addBtn.disabled = false;
       }
      });
      row.append(info, addBtn);
      archResultsHost.append(row);
     });
    } catch (err) {
     setInlineFeedback(cardFeedback, err.message || 'Arşiv araması başarısız.', 'error');
    } finally {
     archSearchBtn.disabled = false;
     archSearchBtn.textContent = 'Ara';
    }
   };
   archSearchBtn.addEventListener('click', runArchiveSearch);
   archQ.addEventListener('keydown', ev => {
    if (ev.key === 'Enter') {
     ev.preventDefault();
     runArchiveSearch();
    }
   });
   archPicker.append(archRow, archResultsHost);
   attBox.append(archPicker);

   // Yeni Dosya Oluşturucu (PDF / DOCX / XLSX)
   const genBox = document.createElement('div');
   genBox.className = 'mail-draft-subpanel';
   genBox.hidden = true;
   const genGrid = document.createElement('div');
   genGrid.className = 'mail-draft-gen-grid';
   const genFmt = document.createElement('select');
   [
    { val: 'pdf', txt: 'PDF Belgesi (.pdf)' },
    { val: 'docx', txt: 'Word Belgesi (.docx)' },
    { val: 'xlsx', txt: 'Excel Tablosu (.xlsx)' }
   ].forEach(o => {
    const opt = document.createElement('option');
    opt.value = o.val;
    opt.textContent = o.txt;
    genFmt.append(opt);
   });
   const genTitle = document.createElement('input');
   genTitle.type = 'text';
   genTitle.placeholder = 'Belge başlığı (ör. Zemin Etüt Teklif Özeti)';
   genTitle.value = d.subject ? String(d.subject).replace(/^(Re|Fw|Fwd):\s*/i, '').slice(0, 80) : '';
   genGrid.append(genFmt, genTitle);

   const genContent = document.createElement('textarea');
   genContent.rows = 4;
   genContent.placeholder = 'Belge içeriğini veya Markdown tablosunu yazın (| Kalem | Birim | Tutar | …)';
   const genActions = document.createElement('div');
   genActions.className = 'mail-style-item-actions';
   const genSubmitBtn = document.createElement('button');
   genSubmitBtn.type = 'button';
   genSubmitBtn.className = 'button mail-primary small-cta';
   genSubmitBtn.textContent = 'Oluştur ve Ekle';
   genSubmitBtn.addEventListener('click', async () => {
    const ttl = genTitle.value.trim();
    const md = genContent.value.trim();
    if (!ttl || !md) {
     setInlineFeedback(cardFeedback, 'Yeni dosya oluşturmak için başlık ve içerik gereklidir.', 'error');
     return;
    }
    genSubmitBtn.disabled = true;
    genSubmitBtn.textContent = 'Oluşturuluyor…';
    setInlineFeedback(cardFeedback, '');
    try {
     await api(`/api/mail/drafts/${encodeURIComponent(d.id)}/attachments/generate`, {
      file_type: genFmt.value,
      title: ttl,
      content_markdown: md
     });
     setInlineFeedback($('mail-global-feedback'), `${genFmt.value.toUpperCase()} dosyası oluşturuldu ve taslağa eklendi.`, 'ok');
     await refreshMailAssistant();
    } catch (err) {
     setInlineFeedback(cardFeedback, err.message || 'Dosya oluşturulamadı.', 'error');
    } finally {
     genSubmitBtn.disabled = false;
     genSubmitBtn.textContent = 'Oluştur ve Ekle';
    }
   });
   genActions.append(genSubmitBtn);
   genBox.append(genGrid, genContent, genActions);
   attBox.append(genBox);

   archToggleBtn.addEventListener('click', () => {
    const willOpen = archPicker.hidden;
    archPicker.hidden = !willOpen;
    if (willOpen) {
     genBox.hidden = true;
     if (!archResultsHost.childNodes.length) runArchiveSearch();
    }
   });
   genToggleBtn.addEventListener('click', () => {
    const willOpen = genBox.hidden;
    genBox.hidden = !willOpen;
    if (willOpen) archPicker.hidden = true;
   });

   editor.append(attBox);

   // İmza ve İmza Görseli Bölümü
   const accObj = mailState.accounts.find(a => String(a.id) === String(d.account_id));
   const accStyle = accObj?.style_profile || {};
   const sigBox = document.createElement('div');
   sigBox.className = 'mail-draft-signature-box';

   const sigCheckLbl = document.createElement('label');
   sigCheckLbl.className = 'check';
   const includeSigCheck = document.createElement('input');
   includeSigCheck.type = 'checkbox';
   includeSigCheck.checked = d.include_signature !== false;
   const sigCheckTxt = document.createElement('span');
   sigCheckTxt.textContent = 'Gönderimde hesap imzasını ve imza görselini ekle';
   sigCheckLbl.append(includeSigCheck, sigCheckTxt);
   sigBox.append(sigCheckLbl);

   const sigPreviewWrap = document.createElement('div');
   sigPreviewWrap.className = 'mail-sig-preview-wrap';
   sigPreviewWrap.hidden = !includeSigCheck.checked;
   if (accStyle.signature_block) {
    const sigTxtEl = document.createElement('pre');
    sigTxtEl.className = 'mail-sig-preview-text';
    sigTxtEl.textContent = accStyle.signature_block;
    sigPreviewWrap.append(sigTxtEl);
   }
   if (accStyle.has_signature_image && accStyle.signature_image_url) {
    const sigImg = document.createElement('img');
    sigImg.className = 'mail-sig-preview-img';
    const sigVer = (mailState.sigVersions && mailState.sigVersions[d.account_id]) || accStyle.signature_image_name || '1';
    sigImg.src = accStyle.signature_image_url + (accStyle.signature_image_url.includes('?') ? '&' : '?') + 'v=' + encodeURIComponent(sigVer);
    sigImg.alt = accStyle.signature_image_name || 'E-posta imza görseli';
    sigPreviewWrap.append(sigImg);
   }
   if (!accStyle.signature_block && !accStyle.has_signature_image) {
    const noSig = document.createElement('p');
    noSig.className = 'mail-style-empty-note';
    noSig.textContent = 'Bu hesap için henüz imza metni veya imza görseli eklenmemiş (Hesaplar → Yazım Karakteri & Hitap Profili bölümünden yükleyebilirsiniz).';
    sigPreviewWrap.append(noSig);
   }
   includeSigCheck.addEventListener('change', () => {
    sigPreviewWrap.hidden = !includeSigCheck.checked;
   });
   sigBox.append(sigPreviewWrap);
   editor.append(sigBox);

   editor.append(cardFeedback);

   const actionsRow = document.createElement('div');
   actionsRow.className = 'mail-draft-actions';

   const leftActs = document.createElement('div');
   leftActs.className = 'mail-draft-actions-left';
   const approveBtn = document.createElement('button');
   approveBtn.type = 'button';
   approveBtn.className = 'button mail-primary';
   approveBtn.textContent = d.status === 'failed' ? 'Yeniden gönder' : 'Onayla ve gönder';
   const openClientBtn = document.createElement('button');
   openClientBtn.type = 'button';
   openClientBtn.className = 'button secondary small-cta mail-draft-open-client-btn';
   openClientBtn.textContent = 'Varsayılan Mailde Aç';
   const emlLink = document.createElement('a');
   emlLink.className = 'button secondary small-cta mail-draft-eml-link';
   emlLink.href = `/api/mail/drafts/${encodeURIComponent(d.id)}/eml`;
   emlLink.setAttribute('download', '');
   emlLink.textContent = '.eml İndir';
   const saveBtn = document.createElement('button');
   saveBtn.type = 'button';
   saveBtn.className = 'button secondary small-cta';
   saveBtn.textContent = 'Değişiklikleri kaydet';
   const regenBtn = document.createElement('button');
   regenBtn.type = 'button';
   regenBtn.className = 'button secondary small-cta';
   regenBtn.textContent = 'Taslağı yeniden üret';
   leftActs.append(approveBtn, openClientBtn, emlLink, saveBtn);
   if (d.source_message_id) leftActs.append(regenBtn);

   const rightActs = document.createElement('div');
   rightActs.className = 'mail-draft-actions-right';
   const rejectBtn = document.createElement('button');
   rejectBtn.type = 'button';
   rejectBtn.className = 'button secondary danger-ghost small-cta';
   rejectBtn.textContent = 'Taslağı sil';
   rightActs.append(rejectBtn);

   actionsRow.append(leftActs, rightActs);
   editor.append(actionsRow);

   const parseCc = () => String(ccInput.value || '').split(/[,;]+/).map(x => x.trim()).filter(Boolean);
   const setCardBusy = busy => {
    approveBtn.disabled = busy;
    openClientBtn.disabled = busy;
    saveBtn.disabled = busy;
    rejectBtn.disabled = busy;
    regenBtn.disabled = busy;
   };

   const saveCurrentDraftState = () => api(`/api/mail/drafts/${encodeURIComponent(d.id)}`, {
    recipient_email: toInput.value.trim(),
    cc_emails: parseCc(),
    subject: subjInput.value.trim(),
    body_text: bodyArea.value,
    include_signature: Boolean(includeSigCheck.checked)
   }, 'PUT');

   openClientBtn.addEventListener('click', async () => {
    setInlineFeedback(cardFeedback, '');
    setCardBusy(true);
    openClientBtn.textContent = 'Açılıyor…';
    try {
     await saveCurrentDraftState();
     const res = await api(`/api/mail/drafts/${encodeURIComponent(d.id)}/open-client`, {});
     if (res.opened) {
      setInlineFeedback(cardFeedback, 'Taslak ekleri ve imzasıyla varsayılan e-posta uygulamanızda açıldı.', 'ok');
     } else if (res.eml_url) {
      const a = document.createElement('a');
      a.href = res.eml_url;
      a.download = res.filename || 'taslak.eml';
      document.body.append(a);
      a.click();
      a.remove();
      setInlineFeedback(cardFeedback, 'Taslak .eml dosyası indirildi; çift tıklayarak varsayılan e-posta programınızda açabilirsiniz.', 'ok');
     }
    } catch (err) {
     setInlineFeedback(cardFeedback, err.message || 'Varsayılan mail uygulaması açılamadı.', 'error');
    } finally {
     setCardBusy(false);
     openClientBtn.textContent = 'Varsayılan Mailde Aç';
    }
   });

   saveBtn.addEventListener('click', async () => {
    setInlineFeedback(cardFeedback, '');
    setCardBusy(true);
    try {
     await saveCurrentDraftState();
     notice('');
     setInlineFeedback($('mail-global-feedback'), 'Taslak güncellendi.', 'ok');
     await refreshMailAssistant();
    } catch (err) {
     const errMsg = err.message || 'Taslak kaydedilemedi.';
     setInlineFeedback(cardFeedback, errMsg, 'error');
     setInlineFeedback($('mail-global-feedback'), errMsg, 'error');
     notice(errMsg, true);
    } finally {
     setCardBusy(false);
    }
   });

   regenBtn.addEventListener('click', async () => {
    setInlineFeedback(cardFeedback, '');
    setCardBusy(true);
    regenBtn.textContent = 'Üretiliyor…';
    try {
     const selectedModel = mailState.defaultDraftModel || $('mail-draft-model-select')?.value || '';
     const res = await api(`/api/mail/messages/${encodeURIComponent(d.source_message_id)}/draft`, {
      draft_model: selectedModel
     });
     notice('');
     if (['draft_created', 'existing_draft', 'auto_sent'].includes(res.action)) {
      const sent = res.action === 'auto_sent';
      setInlineFeedback(
       $('mail-global-feedback'),
       sent ? 'Yanıt ayarlardaki modelle üretildi ve otomatik gönderildi.' : 'Taslak ayarlardaki modelle yeniden üretildi.',
       'ok'
      );
     } else {
      setInlineFeedback($('mail-global-feedback'), res.reason || 'İleti ayarlardaki modelle yeniden değerlendirildi.', 'ok');
     }
     await refreshMailAssistant();
    } catch (err) {
     const errMsg = err.message || 'Taslak yeniden üretilemedi.';
     setInlineFeedback(cardFeedback, errMsg, 'error');
     setInlineFeedback($('mail-global-feedback'), errMsg, 'error');
     notice(errMsg, true);
     setCardBusy(false);
     regenBtn.textContent = 'Taslağı yeniden üret';
    }
   });

   approveBtn.addEventListener('click', async () => {
    setInlineFeedback(cardFeedback, '');
    setCardBusy(true);
    approveBtn.textContent = 'Gönderiliyor…';
    try {
     const targetRecip = toInput.value.trim() || d.recipient_email || '';
     const sendRes = await api(`/api/mail/drafts/${encodeURIComponent(d.id)}/approve`, {
      recipient_email: toInput.value.trim(),
      cc_emails: parseCc(),
      subject: subjInput.value.trim(),
      body_text: bodyArea.value,
      include_signature: Boolean(includeSigCheck.checked)
     });
     notice('');
     const globalFb = $('mail-global-feedback');
     const learnedRuleTxt = sendRes?.learned_feedback?.learned_rule || '';
     const okMsg = learnedRuleTxt
      ? `Yanıt onaylandı ve ${targetRecip} adresine gönderildi. Düzeltmenizden öğrenildi: "${learnedRuleTxt}"`
      : `Yanıt onaylandı ve ${targetRecip} adresine başarıyla gönderildi.`;
     setInlineFeedback(globalFb, okMsg, 'ok');
     globalFb?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
     await refreshMailAssistant();
    } catch (err) {
     const errMsg = err.message || 'E-posta gönderilemedi.';
     setInlineFeedback(cardFeedback, errMsg, 'error');
     setInlineFeedback($('mail-global-feedback'), errMsg, 'error');
     notice(errMsg, true);
     statusBadge.textContent = mailDraftStatusLabels.failed || 'Gönderim Hatası';
     statusBadge.className = 'mail-badge is-danger';
     setCardBusy(false);
     approveBtn.textContent = 'Yeniden gönder';
    }
   });

   rejectBtn.addEventListener('click', async () => {
    setInlineFeedback(cardFeedback, '');
    setCardBusy(true);
    try {
     await api(`/api/mail/drafts/${encodeURIComponent(d.id)}`, undefined, 'DELETE');
     notice('');
     setInlineFeedback($('mail-global-feedback'), 'Taslak reddedildi ve silindi.', 'ok');
     await refreshMailAssistant();
    } catch (err) {
     const errMsg = err.message || 'Taslak silinemedi.';
     setInlineFeedback(cardFeedback, errMsg, 'error');
     setInlineFeedback($('mail-global-feedback'), errMsg, 'error');
     notice(errMsg, true);
     setCardBusy(false);
    }
   });

   content.append(editor);
  } else {
   const sentBody = document.createElement('div');
   sentBody.className = 'mail-orig-body';
   sentBody.textContent = d.body_text || '';
   content.append(sentBody);

   if (draftAtts.length) {
    const sentAttRow = document.createElement('div');
    sentAttRow.className = 'mail-sources-row';
    draftAtts.forEach(att => {
     if (att.download_url) {
      const a = document.createElement('a');
      a.className = 'mail-source-chip';
      a.href = att.download_url;
      a.target = '_blank';
      a.rel = 'noopener';
      a.textContent = `Ek: ${att.filename || 'dosya'}`;
      sentAttRow.append(a);
     } else {
      const sp = document.createElement('span');
      sp.className = 'mail-source-chip';
      sp.textContent = `Ek: ${att.filename || 'dosya'}`;
      sentAttRow.append(sp);
     }
    });
    content.append(sentAttRow);
   }
  }

  content.append(context);
  host.append(card);
 });
}

function renderMailMessages(messages, isSearchMode = false) {
 const host = $('mail-messages-list');
 if (!host) return;
 const expandedMsgs = new Set(Array.from(host.querySelectorAll('details[open][data-msg-id]'), row => row.dataset.msgId));
 host.replaceChildren();
 if (!Array.isArray(messages) || !messages.length) {
  if (isSearchMode) {
   renderMailEmpty(host, 'Eşleşen e-posta yok', 'Farklı bir konu, kişi veya anahtar kelimeyle tekrar deneyin.');
  } else if (!mailState.accounts.length) {
   renderMailEmpty(host, 'İlk hesabınızı bağlayın', 'Taranan gelen ve gönderilen e-postalar burada görünür.', true);
  } else {
   renderMailEmpty(host, 'Bu seçimde e-posta yok', 'Filtreleri değiştirebilir veya hesaplarınızı tarayabilirsiniz.');
  }
  return;
 }

 messages.forEach(m => {
  const card = document.createElement('details');
  card.className = 'mail-item mail-message-card';
  if (m.id) {
   card.dataset.msgId = String(m.id);
   card.open = expandedMsgs.has(String(m.id));
  }

  const head = document.createElement('summary');
  head.className = 'mail-card-head';
  const content = document.createElement('div');
  content.className = 'mail-card-content';

  const tg = document.createElement('div');
  tg.className = 'mail-card-title-group';
  const tr = document.createElement('div');
  tr.className = 'mail-card-title-row';
  const subj = document.createElement('strong');
  subj.textContent = m.subject || '(Konusuz)';
  tr.append(subj);
  const sub = document.createElement('span');
  sub.className = 'admin-row-sub';
  const who = m.sender_name ? `${m.sender_name} <${m.sender_email}>` : (m.sender_email || '');
  const when = m.sent_at ? formatShortTime(m.sent_at) : '';
  sub.textContent = [who, m.account_email, when].filter(Boolean).join(' · ');
  tg.append(tr, sub);

  const rawAtts = Array.isArray(m.attachments) ? m.attachments : [];
  const rawLinks = Array.isArray(m.detected_links) ? m.detected_links : [];

  const badges = document.createElement('div');
  badges.className = 'mail-badges-row';
  if (m.account_is_shared) badges.append(makeMailBadge('Ortak Hesap'));
  badges.append(makeMailBadge(m.folder_role === 'sent' ? 'Gönderilen' : 'Gelen', m.folder_role === 'sent' ? 'is-auto' : ''));
  if (rawAtts.length) badges.append(makeMailBadge(`${number(rawAtts.length)} ek`, 'is-auto'));
  if (rawLinks.length) badges.append(makeMailBadge(`${number(rawLinks.length)} link`, 'is-auto'));
  if (m.triage_status) {
   const pending = ['draft_created','awaiting_attachment_review','model_unavailable','draft_needs_review','queued_for_approval'];
   const sentStates = ['replied', 'auto_replied', 'colleague_replied'];
   const stCls = pending.includes(m.triage_status) ? 'is-pending' : (sentStates.includes(m.triage_status) ? 'is-sent' : '');
   let stText = mailTriageLabels[m.triage_status] || m.triage_status;
   if (m.folder_role === 'inbox' && m.is_replied && (m.replied_by_name || m.replied_by_email)) {
    const whoRep = m.replied_by_name || m.replied_by_email;
    stText = m.triage_status === 'colleague_replied' ? `Ekip Yanıtladı (${whoRep})` : `${stText} (${whoRep})`;
   }
   badges.append(makeMailBadge(stText, stCls));
  }
  head.append(tg, badges);
  card.append(head, content);
  if (Array.isArray(m.match_reasons) && m.match_reasons.length) {
   const reasons = document.createElement('p');
   reasons.className = 'muted small';
   reasons.textContent = 'Eşleşme: ' + m.match_reasons.join(' · ');
   content.append(reasons);
  }

  if (m.body_text || m.snippet) {
   const preview = document.createElement('span');
   preview.className = 'mail-preview';
   preview.textContent = (m.snippet || m.body_text).trim().replace(/\s+/g, ' ');
   tg.append(preview);
   const body = document.createElement('div');
   body.className = 'mail-orig-body';
   body.textContent = m.body_text || m.snippet || '';
   content.append(body);
  }

  const hasResources = rawAtts.length || rawLinks.length
   || (Array.isArray(m.attachment_insights) && m.attachment_insights.length)
   || (Array.isArray(m.link_insights) && m.link_insights.length);
  if (hasResources && m.id) {
   const resNode = buildMailResourceInsightsNode(m, {
    onInspect: async btn => {
     btn.disabled = true;
     const prevTxt = btn.textContent;
     btn.textContent = 'İnceleniyor…';
     try {
      const res = await api(`/api/mail/messages/${encodeURIComponent(m.id)}/inspect`, { force: true });
      const attCnt = Array.isArray(res.attachment_insights) ? res.attachment_insights.length : 0;
      const lnkCnt = Array.isArray(res.link_insights) ? res.link_insights.length : 0;
      setInlineFeedback($('mail-global-feedback'), `İnceleme tamamlandı: ${number(attCnt)} ek, ${number(lnkCnt)} bağlantı işlendi.`, 'ok');
      await refreshMailAssistant();
     } catch (err) {
      setInlineFeedback($('mail-global-feedback'), err.message || 'Ek ve bağlantılar incelenemedi.', 'error');
      btn.disabled = false;
      btn.textContent = prevTxt;
     }
    }
   });
   if (resNode) content.append(resNode);
  }

  if (m.triage_reason) {
   const rNote = document.createElement('p');
   rNote.className = 'muted small';
   rNote.textContent = `Not: ${m.triage_reason}`;
   content.append(rNote);
  }

  if (m.folder_role === 'inbox' && m.id) {
   const foot = document.createElement('div');
   foot.className = 'mail-account-actions';
   const genBtn = document.createElement('button');
   genBtn.type = 'button';
   genBtn.className = 'button secondary small-cta';
   genBtn.textContent = 'Yanıt taslağı oluştur';
   genBtn.addEventListener('click', async () => {
    genBtn.disabled = true;
    genBtn.textContent = 'Taslak hazırlanıyor…';
    try {
     const selectedModel = mailState.defaultDraftModel || $('mail-draft-model-select')?.value || '';
     const res = await api(`/api/mail/messages/${encodeURIComponent(m.id)}/draft`, { draft_model: selectedModel });
     if (['draft_created', 'existing_draft', 'auto_sent'].includes(res.action)) {
      const sent = res.action === 'auto_sent';
      $('mail-drafts-status-filter').value = sent ? 'auto_sent' : 'pending_approval';
      $('mail-drafts-account-filter').value = '';
      setInlineFeedback($('mail-global-feedback'), sent ? 'Yanıt otomatik gönderildi.' : 'Yanıt taslağı incelemeye hazır.', 'ok');
      goToMailTab('drafts');
     } else {
      setInlineFeedback($('mail-global-feedback'), res.reason || 'Bu ileti için yanıt gerekmediği belirlendi.', 'ok');
     }
     await refreshMailAssistant();
    } catch (err) {
     setInlineFeedback($('mail-global-feedback'), err.message || 'Taslak üretilemedi.', 'error');
    } finally {
     genBtn.disabled = false;
     genBtn.textContent = 'Yanıt taslağı oluştur';
    }
   });
   foot.append(genBtn);
   content.append(foot);
  }

  host.append(card);
 });
}

const mailStyleLengthLabels = {
 'kısa_net': 'Kısa ve net',
 'orta': 'Orta uzunlukta',
 'detaylı': 'Detaylı'
};

const mailStyleSourceLabels = {
 'manual': 'Manuel',
 'draft_edit': 'Taslak Düzeltmesi',
 'ai_instruct': 'Yapay Zeka'
};

function buildMailAccountStylePanel(acc, canManage, expandedStyleAccIds) {
 const sp = acc.style_profile || {};
 const formLbl = sp.formality_level || (acc.is_shared ? 'resmi' : 'yarı-resmi');
 const learnedRules = Array.isArray(sp.learned_rules) ? sp.learned_rules : [];
 const exampleItems = Array.isArray(sp.pinned_example_items) ? sp.pinned_example_items : [];
 const summaryTitle = sp.has_profile
  ? `Yazım Karakteri & Hitap Profili · ${formLbl}`
  : 'Yazım Karakteri & Hitap Profili';
 const disc = makeMailDisclosure(summaryTitle, 'mail-options mail-style-panel');
 disc.dataset.styleAcc = String(acc.id);
 disc.open = expandedStyleAccIds.has(String(acc.id));

 const sumBox = document.createElement('div');
 sumBox.className = 'mail-style-summary-box';
 const sumText = document.createElement('p');
 sumText.className = 'mail-style-summary-text';
 sumText.textContent = sp.analysis_summary
  || 'Henüz gönderilmiş mailler üzerinden karakter analizi yapılmadı. "Gönderilenlerden Analiz Et" ile hesabın hitap ve yazım tarzını otomatik çıkarabilirsiniz.';
 sumBox.append(sumText);

 const chipRow = document.createElement('div');
 chipRow.className = 'mail-badges-row';
 if (sp.greeting_style) chipRow.append(makeMailBadge(`Hitap: ${sp.greeting_style}`, 'is-auto'));
 chipRow.append(makeMailBadge(`Resmiyet: ${formLbl}`));
 chipRow.append(makeMailBadge(`Uzunluk: ${mailStyleLengthLabels[sp.length_preference] || sp.length_preference || 'Orta'}`));
 if (sp.closing_style) chipRow.append(makeMailBadge(`Kapanış: ${sp.closing_style}`));
 if (sp.has_signature_image) chipRow.append(makeMailBadge('İmza görseli yüklü', 'is-sent'));
 if (Number(sp.analyzed_sent_count || 0) > 0) {
  chipRow.append(makeMailBadge(`${number(sp.analyzed_sent_count)} gönderilen incelendi`, 'is-sent'));
 }
 if (sp.custom_rules) chipRow.append(makeMailBadge('Özel kural tanımlı', 'is-pending'));
 if (learnedRules.length) chipRow.append(makeMailBadge(`${number(learnedRules.length)} öğrenilen kural`, 'is-auto'));
 if (exampleItems.length) chipRow.append(makeMailBadge(`${number(exampleItems.length)} altın örnek`, 'is-sent'));
 sumBox.append(chipRow);
 disc.append(sumBox);

 const recips = Array.isArray(sp.recipient_styles) ? sp.recipient_styles : [];
 if (recips.length) {
  const recWrap = document.createElement('div');
  recWrap.className = 'mail-style-recips';
  const recLbl = document.createElement('span');
  recLbl.className = 'mail-tender-col-label';
  recLbl.textContent = 'Alıcı bazlı son hitap hafızası';
  const recRow = document.createElement('div');
  recRow.className = 'mail-tender-work-row';
  recips.forEach(r => {
   const chip = document.createElement('span');
   chip.className = 'mail-work-chip';
   const who = r.recipient_name || r.recipient_email;
   chip.textContent = `${who} → "${r.last_greeting}" (${number(r.sent_count || 1)})`;
   recRow.append(chip);
  });
  recWrap.append(recLbl, recRow);
  disc.append(recWrap);
 }

 if (canManage) {
  const aiBox = document.createElement('div');
  aiBox.className = 'mail-style-ai-box';
  const aiLbl = document.createElement('label');
  const aiInId = `mail-style-${acc.id}-ai-instruct`;
  aiLbl.htmlFor = aiInId;
  aiLbl.className = 'mail-tender-col-label';
  aiLbl.textContent = 'Yapay Zekaya Talimat Ver (Kuralları veya Örnekleri Doğal Dille Düzenle / Sil)';
  const aiRow = document.createElement('div');
  aiRow.className = 'mail-style-ai-row';
  const aiIn = document.createElement('input');
  aiIn.type = 'text';
  aiIn.id = aiInId;
  aiIn.className = 'mail-style-ai-input';
  aiIn.placeholder = "Örn. '1. örneği sil', 'Tekliflerde KDV hariç belirt kuralı ekle' veya 'Daha resmi yaz'";
  const aiBtn = document.createElement('button');
  aiBtn.type = 'button';
  aiBtn.className = 'button secondary small-cta mail-style-ai-instruct-btn';
  aiBtn.textContent = 'Yapay Zeka ile Uygula';
  const runAiInstruct = async () => {
   const inst = aiIn.value.trim();
   if (inst.length < 2) {
    setInlineFeedback($('mail-global-feedback'), 'Lütfen yapay zekaya en az birkaç kelimelik bir talimat yazın.', 'error');
    return;
   }
   aiBtn.disabled = true;
   aiBtn.textContent = 'Uygulanıyor…';
   try {
    const res = await api(`/api/mail/accounts/${encodeURIComponent(acc.id)}/style-profile/instruct`, {
     instruction: inst
    });
    aiIn.value = '';
    setInlineFeedback($('mail-global-feedback'), `${acc.email_address}: ${res.summary || 'Talimat uygulandı.'}`, 'ok');
    await refreshMailAssistant();
   } catch (err) {
    setInlineFeedback($('mail-global-feedback'), err.message || 'Talimat uygulanamadı.', 'error');
   } finally {
    aiBtn.disabled = false;
    aiBtn.textContent = 'Yapay Zeka ile Uygula';
   }
  };
  aiBtn.addEventListener('click', runAiInstruct);
  aiIn.addEventListener('keydown', ev => {
   if (ev.key === 'Enter') {
    ev.preventDefault();
    runAiInstruct();
   }
  });
  aiRow.append(aiIn, aiBtn);
  aiBox.append(aiLbl, aiRow);
  disc.append(aiBox);
 }

 // Taslak Düzeltmelerinden Öğrenilen Kurallar (Tek Tek Düzenle / Sil / Ekle)
 const rulesListSection = document.createElement('div');
 rulesListSection.className = 'mail-style-items-section mail-style-learned-rules-section';
 const rulesHdr = document.createElement('div');
 rulesHdr.className = 'mail-style-items-hdr';
 const rulesTitle = document.createElement('span');
 rulesTitle.className = 'mail-tender-col-label';
 rulesTitle.textContent = `Öğrenilen Kurallar (${number(learnedRules.length)})`;
 rulesHdr.append(rulesTitle);
 rulesListSection.append(rulesHdr);

 if (learnedRules.length) {
  const rulesStack = document.createElement('div');
  rulesStack.className = 'mail-style-items-stack';
  learnedRules.forEach((lr, idx) => {
   const rowCard = document.createElement('div');
   rowCard.className = 'mail-style-item-card';
   rowCard.dataset.ruleId = String(lr.id);

   const topMeta = document.createElement('div');
   topMeta.className = 'mail-style-item-meta';
   topMeta.append(makeMailBadge(`#${idx + 1} · ${mailStyleSourceLabels[lr.source] || lr.source || 'Öğrenildi'}`, lr.source === 'draft_edit' ? 'is-auto' : 'is-pending'));
   if (lr.reason) {
    const rsn = document.createElement('span');
    rsn.className = 'mail-style-item-reason';
    rsn.textContent = lr.reason;
    topMeta.append(rsn);
   }

   const rInput = document.createElement('input');
   rInput.type = 'text';
   rInput.className = 'mail-style-rule-input';
   rInput.value = lr.rule || '';
   if (!canManage) rInput.disabled = true;

   rowCard.append(topMeta, rInput);
   if (canManage) {
    const rActs = document.createElement('div');
    rActs.className = 'mail-style-item-actions';
    const saveRuleBtn = document.createElement('button');
    saveRuleBtn.type = 'button';
    saveRuleBtn.className = 'button secondary small-cta mail-style-rule-save-btn';
    saveRuleBtn.textContent = 'Güncelle';
    saveRuleBtn.addEventListener('click', async () => {
     saveRuleBtn.disabled = true;
     try {
      await api(
       `/api/mail/accounts/${encodeURIComponent(acc.id)}/style-profile/rules/${encodeURIComponent(lr.id)}`,
       { rule: rInput.value.trim() },
       'PUT'
      );
      setInlineFeedback($('mail-global-feedback'), 'Öğrenilen kural güncellendi.', 'ok');
      await refreshMailAssistant();
     } catch (err) {
      setInlineFeedback($('mail-global-feedback'), err.message || 'Kural güncellenemedi.', 'error');
     } finally {
      saveRuleBtn.disabled = false;
     }
    });

    const delRuleBtn = document.createElement('button');
    delRuleBtn.type = 'button';
    delRuleBtn.className = 'button danger small-cta mail-style-rule-del-btn';
    delRuleBtn.textContent = 'Sil';
    delRuleBtn.addEventListener('click', async () => {
     delRuleBtn.disabled = true;
     try {
      await api(
       `/api/mail/accounts/${encodeURIComponent(acc.id)}/style-profile/rules/${encodeURIComponent(lr.id)}`,
       null,
       'DELETE'
      );
      setInlineFeedback($('mail-global-feedback'), 'Öğrenilen kural silindi.', 'ok');
      await refreshMailAssistant();
     } catch (err) {
      setInlineFeedback($('mail-global-feedback'), err.message || 'Kural silinemedi.', 'error');
     } finally {
      delRuleBtn.disabled = false;
     }
    });
    rActs.append(saveRuleBtn, delRuleBtn);
    rowCard.append(rActs);
   }
   rulesStack.append(rowCard);
  });
  rulesListSection.append(rulesStack);
 } else {
  const emptyRuleNote = document.createElement('p');
  emptyRuleNote.className = 'mail-style-empty-note';
  emptyRuleNote.textContent = 'Bir e-posta taslağını düzenleyip gönderdiğinizde yaptığınız değişikliklerden burada otomatik kurallar oluşur.';
  rulesListSection.append(emptyRuleNote);
 }

 if (canManage) {
  const addRuleRow = document.createElement('div');
  addRuleRow.className = 'mail-style-ai-row';
  const addRuleIn = document.createElement('input');
  addRuleIn.type = 'text';
  addRuleIn.className = 'mail-style-add-rule-input';
  addRuleIn.placeholder = 'Yeni kural ekle (ör. Tekliflerde 15 gün opsiyon belirt)…';
  const addRuleBtn = document.createElement('button');
  addRuleBtn.type = 'button';
  addRuleBtn.className = 'button secondary small-cta mail-style-add-rule-btn';
  addRuleBtn.textContent = 'Kural Ekle';
  addRuleBtn.addEventListener('click', async () => {
   if (!addRuleIn.value.trim()) return;
   addRuleBtn.disabled = true;
   try {
    await api(`/api/mail/accounts/${encodeURIComponent(acc.id)}/style-profile/rules`, {
     rule: addRuleIn.value.trim()
    });
    addRuleIn.value = '';
    setInlineFeedback($('mail-global-feedback'), 'Yeni kural eklendi.', 'ok');
    await refreshMailAssistant();
   } catch (err) {
    setInlineFeedback($('mail-global-feedback'), err.message || 'Kural eklenemedi.', 'error');
   } finally {
    addRuleBtn.disabled = false;
   }
  });
  addRuleRow.append(addRuleIn, addRuleBtn);
  rulesListSection.append(addRuleRow);
 }
 disc.append(rulesListSection);

 // Altın Örnekler (Tek Tek Düzenle / Sil)
 const exListSection = document.createElement('div');
 exListSection.className = 'mail-style-items-section mail-style-examples-cards-section';
 const exHdr = document.createElement('div');
 exHdr.className = 'mail-style-items-hdr';
 const exTitle = document.createElement('span');
 exTitle.className = 'mail-tender-col-label';
 exTitle.textContent = `Kayıtlı Altın Örnekler (${number(exampleItems.length)})`;
 exHdr.append(exTitle);
 exListSection.append(exHdr);

 if (exampleItems.length) {
  const exStack = document.createElement('div');
  exStack.className = 'mail-style-items-stack';
  exampleItems.forEach((ex, idx) => {
   const exCard = document.createElement('div');
   exCard.className = 'mail-style-item-card';
   exCard.dataset.exampleId = String(ex.id);

   const exMeta = document.createElement('div');
   exMeta.className = 'mail-style-item-meta';
   exMeta.append(makeMailBadge(`Örnek #${idx + 1} · ${mailStyleSourceLabels[ex.source] || ex.source || 'Manuel'}`, ex.source === 'draft_edit' ? 'is-auto' : 'is-sent'));

   const exLblIn = document.createElement('input');
   exLblIn.type = 'text';
   exLblIn.className = 'mail-style-example-label-input';
   exLblIn.placeholder = 'Başlık / Konu (isteğe bağlı)';
   exLblIn.value = ex.label || '';
   if (!canManage) exLblIn.disabled = true;

   const exTextIn = document.createElement('textarea');
   exTextIn.rows = 3;
   exTextIn.className = 'mail-style-example-text-input';
   exTextIn.value = ex.text || '';
   if (!canManage) exTextIn.disabled = true;

   exCard.append(exMeta, exLblIn, exTextIn);
   if (canManage) {
    const exActs = document.createElement('div');
    exActs.className = 'mail-style-item-actions';
    const saveExBtn = document.createElement('button');
    saveExBtn.type = 'button';
    saveExBtn.className = 'button secondary small-cta mail-style-ex-save-btn';
    saveExBtn.textContent = 'Örneği Güncelle';
    saveExBtn.addEventListener('click', async () => {
     saveExBtn.disabled = true;
     try {
      await api(
       `/api/mail/accounts/${encodeURIComponent(acc.id)}/style-profile/examples/${encodeURIComponent(ex.id)}`,
       { text: exTextIn.value.trim(), label: exLblIn.value.trim() },
       'PUT'
      );
      setInlineFeedback($('mail-global-feedback'), `Altın örnek #${idx + 1} güncellendi.`, 'ok');
      await refreshMailAssistant();
     } catch (err) {
      setInlineFeedback($('mail-global-feedback'), err.message || 'Örnek güncellenemedi.', 'error');
     } finally {
      saveExBtn.disabled = false;
     }
    });

    const delExBtn = document.createElement('button');
    delExBtn.type = 'button';
    delExBtn.className = 'button danger small-cta mail-style-ex-del-btn';
    delExBtn.textContent = 'Örneği Sil';
    delExBtn.addEventListener('click', async () => {
     delExBtn.disabled = true;
     try {
      await api(
       `/api/mail/accounts/${encodeURIComponent(acc.id)}/style-profile/examples/${encodeURIComponent(ex.id)}`,
       null,
       'DELETE'
      );
      setInlineFeedback($('mail-global-feedback'), `Altın örnek #${idx + 1} silindi.`, 'ok');
      await refreshMailAssistant();
     } catch (err) {
      setInlineFeedback($('mail-global-feedback'), err.message || 'Örnek silinemedi.', 'error');
     } finally {
      delExBtn.disabled = false;
     }
    });
    exActs.append(saveExBtn, delExBtn);
    exCard.append(exActs);
   }
   exStack.append(exCard);
  });
  exListSection.append(exStack);
 } else {
  const emptyExNote = document.createElement('p');
  emptyExNote.className = 'mail-style-empty-note';
  emptyExNote.textContent = 'Henüz kayıtlı altın örnek yok. Aşağıdaki kutuya yazabilir veya taslağı düzenleyip göndererek otomatik ekleyebilirsiniz.';
  exListSection.append(emptyExNote);
 }
 disc.append(exListSection);

 const formGrid = document.createElement('div');
 formGrid.className = 'mail-style-form-grid';

 const makeField = (idSuffix, labelText, el) => {
  const wrap = document.createElement('div');
  wrap.className = 'mail-style-field';
  const lbl = document.createElement('label');
  el.id = `mail-style-${acc.id}-${idSuffix}`;
  lbl.htmlFor = el.id;
  lbl.textContent = labelText;
  if (!canManage) el.disabled = true;
  wrap.append(lbl, el);
  return wrap;
 };

 const greetIn = document.createElement('input');
 greetIn.type = 'text';
 greetIn.placeholder = 'Örn. Merhaba [Ad] Bey/Hanım';
 greetIn.value = sp.greeting_style || '';

 const formSel = document.createElement('select');
 [
  { val: 'resmi', txt: 'Resmi (Sayın Yetkili / Bey)' },
  { val: 'yarı-resmi', txt: 'Yarı-resmi (Merhaba [Ad] Bey)' },
  { val: 'samimi', txt: 'Samimi (Selam / İçten)' }
 ].forEach(opt => {
  const o = document.createElement('option');
  o.value = opt.val;
  o.textContent = opt.txt;
  formSel.append(o);
 });
 formSel.value = formLbl;

 const lenSel = document.createElement('select');
 [
  { val: 'kısa_net', txt: 'Kısa ve net' },
  { val: 'orta', txt: 'Orta uzunlukta' },
  { val: 'detaylı', txt: 'Detaylı ve açıklayıcı' }
 ].forEach(opt => {
  const o = document.createElement('option');
  o.value = opt.val;
  o.textContent = opt.txt;
  lenSel.append(o);
 });
 lenSel.value = sp.length_preference || 'orta';

 const closeIn = document.createElement('input');
 closeIn.type = 'text';
 closeIn.placeholder = 'Örn. İyi çalışmalar dileriz';
 closeIn.value = sp.closing_style || '';

 const sigIn = document.createElement('textarea');
 sigIn.rows = 2;
 sigIn.placeholder = 'Örn. Yakup Alkan / İstanbulzemin';
 sigIn.value = sp.signature_block || '';

 const toneIn = document.createElement('input');
 toneIn.type = 'text';
 toneIn.placeholder = 'Örn. Maddeli, net ve sayılara odaklanan yanıtlar';
 toneIn.value = sp.tone_notes || '';

 const rulesIn = document.createElement('textarea');
 rulesIn.rows = 2;
 rulesIn.placeholder = 'Örn. Tekliflerde KDV hariç belirt; metraj net değilse önce teyit iste.';
 rulesIn.value = sp.custom_rules || '';

 const examplesIn = document.createElement('textarea');
 examplesIn.rows = 3;
 examplesIn.placeholder = "Asistanın örnek almasını istediğiniz 1-2 ideal e-posta yanıtını buraya yazın (birden fazla örnek için '---' kullanın).";
 examplesIn.value = Array.isArray(sp.pinned_examples) ? sp.pinned_examples.join('\n---\n') : '';

 const sigWrap = makeField('sig', 'İmza bloğu', sigIn);
 const toneWrap = makeField('tone', 'Üslup notları', toneIn);
 const rulesWrap = makeField('rules', 'Özel yazım kuralları (asistana kalıcı talimat)', rulesIn);
 rulesWrap.classList.add('is-wide');
 const exWrap = makeField('examples', "Toplu örnek metin alanı ('---' ile ayırarak hızlıca ekleyin/düzenleyin)", examplesIn);
 exWrap.classList.add('is-wide');

 formGrid.append(
  makeField('greeting', 'Tercih edilen hitap biçimi', greetIn),
  makeField('formality', 'Resmiyet düzeyi', formSel),
  makeField('length', 'Yanıt uzunluğu', lenSel),
  makeField('closing', 'Kapanış kalıbı', closeIn),
  sigWrap,
  toneWrap,
  rulesWrap,
  exWrap
 );
 disc.append(formGrid);

 const sigImgSection = document.createElement('div');
 sigImgSection.className = 'mail-style-items-section mail-style-signature-section';
 const sigImgHdr = document.createElement('div');
 sigImgHdr.className = 'mail-style-items-hdr';
 const sigImgTitle = document.createElement('span');
 sigImgTitle.className = 'mail-tender-col-label';
 sigImgTitle.textContent = 'E-posta İmza Görseli (PNG / JPG / WEBP, en fazla 2 MB)';
 sigImgHdr.append(sigImgTitle);
 sigImgSection.append(sigImgHdr);

 if (sp.has_signature_image && sp.signature_image_url) {
  const curSigWrap = document.createElement('div');
  curSigWrap.className = 'mail-sig-preview-wrap';
  const curSigImg = document.createElement('img');
  curSigImg.className = 'mail-sig-preview-img';
  const sigVer = (mailState.sigVersions && mailState.sigVersions[acc.id]) || sp.signature_image_name || '1';
  curSigImg.src = sp.signature_image_url + (sp.signature_image_url.includes('?') ? '&' : '?') + 'v=' + encodeURIComponent(sigVer);
  curSigImg.alt = sp.signature_image_name || 'İmza görseli';
  const curSigName = document.createElement('p');
  curSigName.className = 'mail-style-empty-note';
  curSigName.textContent = `Yüklü görsel: ${sp.signature_image_name || 'imza'}`;
  curSigWrap.append(curSigImg, curSigName);
  sigImgSection.append(curSigWrap);
 } else {
  const noSigImg = document.createElement('p');
  noSigImg.className = 'mail-style-empty-note';
  noSigImg.textContent = 'Henüz imza görseli yüklenmedi. Yüklediğiniz logo veya imza kartı otomatik olarak e-postaların altına gömülür.';
  sigImgSection.append(noSigImg);
 }

 if (canManage) {
  const sigImgActs = document.createElement('div');
  sigImgActs.className = 'mail-account-actions';
  const sigFileIn = document.createElement('input');
  sigFileIn.type = 'file';
  sigFileIn.accept = 'image/png,image/jpeg,image/webp,image/gif';
  sigFileIn.hidden = true;
  const sigUpBtn = document.createElement('button');
  sigUpBtn.type = 'button';
  sigUpBtn.className = 'button secondary small-cta mail-style-sig-upload-btn';
  sigUpBtn.textContent = sp.has_signature_image ? 'İmza Görselini Değiştir' : 'İmza Görseli Yükle';
  sigUpBtn.addEventListener('click', () => sigFileIn.click());
  sigFileIn.addEventListener('change', async () => {
   const f = sigFileIn.files && sigFileIn.files[0];
   sigFileIn.value = '';
   if (!f) return;
   sigUpBtn.disabled = true;
   sigUpBtn.textContent = 'Yükleniyor…';
   try {
    const b64 = await readFileAsBase64(f);
    await api(`/api/mail/accounts/${encodeURIComponent(acc.id)}/signature-image`, {
     file_name: f.name || 'imza.png',
     content_base64: b64,
     mime_type: f.type || ''
    });
    mailState.sigVersions[acc.id] = Date.now();
    setInlineFeedback($('mail-global-feedback'), `${acc.email_address} için imza görseli kaydedildi.`, 'ok');
    await refreshMailAssistant();
   } catch (err) {
    setInlineFeedback($('mail-global-feedback'), err.message || 'İmza görseli yüklenemedi.', 'error');
   } finally {
    sigUpBtn.disabled = false;
    sigUpBtn.textContent = sp.has_signature_image ? 'İmza Görselini Değiştir' : 'İmza Görseli Yükle';
   }
  });
  sigImgActs.append(sigFileIn, sigUpBtn);

  if (sp.has_signature_image) {
   const sigDelBtn = document.createElement('button');
   sigDelBtn.type = 'button';
   sigDelBtn.className = 'button secondary danger-ghost small-cta mail-style-sig-del-btn';
   sigDelBtn.textContent = 'Görseli Kaldır';
   sigDelBtn.addEventListener('click', async () => {
    sigDelBtn.disabled = true;
    try {
     await api(`/api/mail/accounts/${encodeURIComponent(acc.id)}/signature-image`, undefined, 'DELETE');
     mailState.sigVersions[acc.id] = Date.now();
     setInlineFeedback($('mail-global-feedback'), `${acc.email_address} imza görseli kaldırıldı.`, 'ok');
     await refreshMailAssistant();
    } catch (err) {
     setInlineFeedback($('mail-global-feedback'), err.message || 'İmza görseli kaldırılamadı.', 'error');
     sigDelBtn.disabled = false;
    }
   });
   sigImgActs.append(sigDelBtn);
  }
  sigImgSection.append(sigImgActs);
 }
 disc.append(sigImgSection);

 if (canManage) {
  const acts = document.createElement('div');
  acts.className = 'mail-account-actions';

  const analyzeBtn = document.createElement('button');
  analyzeBtn.type = 'button';
  analyzeBtn.className = 'button secondary small-cta mail-style-analyze-btn';
  analyzeBtn.textContent = 'Gönderilenlerden Analiz Et';
  analyzeBtn.addEventListener('click', async () => {
   analyzeBtn.disabled = true;
   analyzeBtn.textContent = 'Analiz ediliyor…';
   try {
    await api(`/api/mail/accounts/${encodeURIComponent(acc.id)}/style-profile/analyze`, { use_llm: true });
    setInlineFeedback($('mail-global-feedback'), `${acc.email_address} için yazım karakteri ve hitap analizi güncellendi.`, 'ok');
    await refreshMailAssistant();
   } catch (err) {
    setInlineFeedback($('mail-global-feedback'), err.message || 'Karakter analizi yapılamadı.', 'error');
   } finally {
    analyzeBtn.disabled = false;
    analyzeBtn.textContent = 'Gönderilenlerden Analiz Et';
   }
  });

  const saveBtn = document.createElement('button');
  saveBtn.type = 'button';
  saveBtn.className = 'button mail-primary small-cta mail-style-save-btn';
  saveBtn.textContent = 'Karakter Profilini Kaydet';
  saveBtn.addEventListener('click', async () => {
   saveBtn.disabled = true;
   saveBtn.textContent = 'Kaydediliyor…';
   try {
    await api(
     `/api/mail/accounts/${encodeURIComponent(acc.id)}/style-profile`,
     {
      greeting_style: greetIn.value.trim(),
      formality_level: formSel.value,
      length_preference: lenSel.value,
      closing_style: closeIn.value.trim(),
      signature_block: sigIn.value.trim(),
      tone_notes: toneIn.value.trim(),
      custom_rules: rulesIn.value.trim(),
      pinned_examples: examplesIn.value.trim()
     },
     'PUT'
    );
    setInlineFeedback($('mail-global-feedback'), `${acc.email_address} için yazım karakteri profili kaydedildi.`, 'ok');
    await refreshMailAssistant();
   } catch (err) {
    setInlineFeedback($('mail-global-feedback'), err.message || 'Karakter profili kaydedilemedi.', 'error');
   } finally {
    saveBtn.disabled = false;
    saveBtn.textContent = 'Karakter Profilini Kaydet';
   }
  });

  acts.append(analyzeBtn, saveBtn);
  disc.append(acts);
 }
 return disc;
}

function renderMailAccounts(accounts) {
 const host = $('mail-accounts-list');
 if (!host) return;
 const expandedStyleAccIds = new Set(Array.from(host.querySelectorAll('details[open][data-style-acc]'), el => el.dataset.styleAcc));
 host.replaceChildren();
 if (!Array.isArray(accounts) || !accounts.length) {
  renderMailEmpty(host, 'Henüz bağlı hesap yok', 'Başlamak için Google hesabınızla giriş yapın veya hesabınızı elle bağlayın.');
  return;
 }

 accounts.forEach(acc => {
  const card = document.createElement('article');
  card.className = 'mail-item mail-account-card';
  card.dataset.accountId = String(acc.id);

  const head = document.createElement('div');
  head.className = 'mail-card-head';

  const tg = document.createElement('div');
  tg.className = 'mail-card-title-group';
  const tr = document.createElement('div');
  tr.className = 'mail-card-title-row';
  const nameStrong = document.createElement('strong');
  nameStrong.textContent = acc.display_name ? `${acc.display_name} <${acc.email_address}>` : acc.email_address;
  tr.append(nameStrong);
  const sub = document.createElement('span');
  sub.className = 'admin-row-sub';
  sub.textContent = acc.last_sync_message || (acc.last_sync_at ? `Son tarama: ${formatShortTime(acc.last_sync_at)}` : 'Henüz geçmiş taraması yapılmadı');
  tg.append(tr, sub);

  const badges = document.createElement('div');
  badges.className = 'mail-badges-row';
  if (acc.is_shared) badges.append(makeMailBadge('Ortak Hesap', 'is-auto'));
  if (!acc.is_owner && (acc.owner_display_name || acc.owner_email)) {
   badges.append(makeMailBadge(`Sahip: ${acc.owner_display_name || acc.owner_email}`));
  }
  badges.append(makeMailBadge(mailProviderLabels[acc.provider_type] || acc.provider_type));
  const isAuto = acc.automation_mode === 'auto_reply';
  badges.append(makeMailBadge(isAuto ? 'Otomatik gönderim' : 'Onaylı gönderim', isAuto ? 'is-auto' : 'is-pending'));
  badges.append(makeMailBadge(acc.enabled ? 'Etkin' : 'Duraklatıldı', acc.enabled ? 'is-sent' : ''));
  if (acc.draft_model) badges.append(makeMailBadge(formatMailModelLabel(acc.draft_model)));
  head.append(tg, badges);
  card.append(head);

  const st = acc.stats || {};
  const statsRow = document.createElement('div');
  statsRow.className = 'mail-account-stats';
  statsRow.textContent = `Toplam ${number(st.total_messages || 0)} ileti · ${number(st.inbox_messages || 0)} gelen · ${number(st.sent_messages || 0)} gönderilen · ${number(st.pending_drafts || 0)} bekleyen taslak`;
  card.append(statsRow);

  if (acc.last_error) {
   const errNote = document.createElement('div');
   errNote.className = 'auth-feedback is-error';
   errNote.textContent = `Son hata: ${acc.last_error}`;
   card.append(errNote);
  }

  const acts = document.createElement('div');
  acts.className = 'mail-account-actions';

  const syncBtn = document.createElement('button');
  syncBtn.type = 'button';
  syncBtn.className = 'button secondary small-cta';
  syncBtn.textContent = 'Hesabı tara';

  const procBtn = document.createElement('button');
  procBtn.type = 'button';
  procBtn.className = 'button secondary small-cta';
  procBtn.textContent = 'Yeni iletileri değerlendir';

  const testBtn = document.createElement('button');
  testBtn.type = 'button';
  testBtn.className = 'button secondary small-cta';
  testBtn.textContent = 'Bağlantıyı test et';

  const modeBtn = document.createElement('button');
  modeBtn.type = 'button';
  modeBtn.className = 'button secondary small-cta';
  modeBtn.textContent = isAuto ? 'Onayımla gönder' : 'Otomatik gönder';

  const editBtn = document.createElement('button');
  editBtn.type = 'button';
  editBtn.className = 'button secondary small-cta';
  editBtn.textContent = 'Düzenle';

  const delBtn = document.createElement('button');
  delBtn.type = 'button';
  delBtn.className = 'button secondary danger-ghost small-cta';
  delBtn.textContent = 'Sil';

  syncBtn.addEventListener('click', async () => {
   syncBtn.disabled = true;
   syncBtn.textContent = 'Taranıyor…';
   try {
    const res = await api(`/api/mail/accounts/${encodeURIComponent(acc.id)}/sync`, { process_new: true });
    setInlineFeedback($('mail-global-feedback'), res.message || 'E-posta geçmişi tarandı ve vektörlendi.', 'ok');
    await refreshMailAssistant();
   } catch (err) {
    setInlineFeedback($('mail-global-feedback'), err.message || 'Tarama başarısız.', 'error');
    if (err.status === 429) await refreshMailAssistant().catch(() => {});
   } finally {
    syncBtn.disabled = false;
    syncBtn.textContent = 'Hesabı tara';
   }
  });

  procBtn.addEventListener('click', async () => {
   procBtn.disabled = true;
   procBtn.textContent = 'İnceleniyor…';
   try {
    const res = await api(`/api/mail/accounts/${encodeURIComponent(acc.id)}/process`, {});
    setInlineFeedback(
     $('mail-global-feedback'),
     `${res.checked || 0} ileti kontrol edildi · ${res.draft_created || 0} taslak, ${res.auto_sent || 0} otomatik yanıt, ${res.skipped || 0} atlandı.`,
     'ok'
    );
    await refreshMailAssistant();
   } catch (err) {
    setInlineFeedback($('mail-global-feedback'), err.message || 'Değerlendirme başarısız.', 'error');
   } finally {
    procBtn.disabled = false;
    procBtn.textContent = 'Yeni iletileri değerlendir';
   }
  });

  testBtn.addEventListener('click', async () => {
   testBtn.disabled = true;
   testBtn.textContent = 'Test ediliyor…';
   try {
    const res = await api(`/api/mail/accounts/${encodeURIComponent(acc.id)}/test`, {});
    setInlineFeedback($('mail-global-feedback'), res.message || 'Bağlantı başarılı.', 'ok');
   } catch (err) {
    setInlineFeedback($('mail-global-feedback'), err.message || 'Bağlantı testi başarısız.', 'error');
   } finally {
    testBtn.disabled = false;
    testBtn.textContent = 'Bağlantıyı test et';
   }
  });

  modeBtn.addEventListener('click', async () => {
   modeBtn.disabled = true;
   try {
    const nextMode = isAuto ? 'draft_approval' : 'auto_reply';
    await api('/api/mail/accounts', {
     id: acc.id,
     email_address: acc.email_address,
     display_name: acc.display_name,
     provider_type: acc.provider_type,
     automation_mode: nextMode,
     enabled: acc.enabled,
     poll_interval_sec: acc.poll_interval_sec,
     sync_limit: acc.sync_limit,
     is_shared: Boolean(acc.is_shared),
     ignore_forwarded_shared: acc.ignore_forwarded_shared !== false
    });
    setInlineFeedback(
     $('mail-global-feedback'),
     nextMode === 'auto_reply'
      ? `${acc.email_address} için Tam Yetki (otomatik yanıt) etkinleştirildi.`
      : `${acc.email_address} için Taslak Onayı moduna geçildi.`,
     'ok'
    );
    await refreshMailAssistant();
   } catch (err) {
    setInlineFeedback($('mail-global-feedback'), err.message || 'Mod değiştirilemedi.', 'error');
   } finally {
    modeBtn.disabled = false;
   }
  });

  editBtn.addEventListener('click', () => {
   const cfg = acc.config || {};
   syncMailModelSelectors();
   if ($('mail-acc-id')) $('mail-acc-id').value = acc.id;
   if ($('mail-acc-provider')) $('mail-acc-provider').value = acc.provider_type || 'imap_smtp';
   if ($('mail-acc-email')) $('mail-acc-email').value = acc.email_address || '';
   if ($('mail-acc-display-name')) $('mail-acc-display-name').value = acc.display_name || '';
   if ($('mail-acc-mode')) $('mail-acc-mode').value = acc.automation_mode || 'draft_approval';
   if ($('mail-acc-username')) $('mail-acc-username').value = cfg.username || '';
   if ($('mail-acc-imap-host')) $('mail-acc-imap-host').value = cfg.imap_host || '';
   if ($('mail-acc-imap-port')) $('mail-acc-imap-port').value = String(cfg.imap_port || 993);
   if ($('mail-acc-imap-security')) $('mail-acc-imap-security').value = cfg.imap_security || 'ssl';
   if ($('mail-acc-smtp-host')) $('mail-acc-smtp-host').value = cfg.smtp_host || '';
   if ($('mail-acc-smtp-port')) $('mail-acc-smtp-port').value = String(cfg.smtp_port || 465);
   if ($('mail-acc-smtp-security')) $('mail-acc-smtp-security').value = cfg.smtp_security || 'ssl';
   if ($('mail-acc-sync-limit')) $('mail-acc-sync-limit').value = String(acc.sync_limit || 500);
   if ($('mail-acc-poll-interval')) $('mail-acc-poll-interval').value = String(acc.poll_interval_sec || 120);
   if ($('mail-acc-enabled')) $('mail-acc-enabled').checked = Boolean(acc.enabled);
   if ($('mail-acc-is-shared')) {
    $('mail-acc-is-shared').checked = Boolean(acc.is_shared);
    $('mail-acc-is-shared').dataset.userTouched = '1';
   }
   if ($('mail-acc-ignore-shared-forwards')) {
    $('mail-acc-ignore-shared-forwards').checked = acc.ignore_forwarded_shared !== false;
   }
   if ($('mail-acc-shared-forwards')) {
    $('mail-acc-shared-forwards').value = Array.isArray(acc.shared_forward_addresses) ? acc.shared_forward_addresses.join(', ') : '';
   }
   if ($('mail-acc-password')) {
    $('mail-acc-password').value = '';
    $('mail-acc-password').placeholder = 'Mevcut parolayı korumak için boş bırakın';
   }
   if ($('mail-account-form-title')) $('mail-account-form-title').textContent = `Hesabı Düzenle: ${acc.email_address}`;
   if ($('mail-account-reset-btn')) $('mail-account-reset-btn').hidden = false;
   if ($('mail-account-save-btn')) $('mail-account-save-btn').textContent = 'Değişiklikleri kaydet';
   updateMailProviderFields();
   $('mail-manual-connect').open = true;
   $('mail-manual-summary').textContent = 'Hesabı düzenle';
   $('mail-acc-provider')?.focus();
  });

  delBtn.addEventListener('click', async () => {
   delBtn.disabled = true;
   try {
    await api(`/api/mail/accounts/${encodeURIComponent(acc.id)}`, null, 'DELETE');
    setInlineFeedback($('mail-global-feedback'), `${acc.email_address} hesabı ve ilişkili taslaklar silindi.`, 'ok');
    await refreshMailAssistant();
   } catch (err) {
    setInlineFeedback($('mail-global-feedback'), err.message || 'Hesap silinemedi.', 'error');
    delBtn.disabled = false;
   }
  });

  const canManage = acc.is_owner !== false || isAdminUser() || Boolean(state.auth?.permissions?.can_manage_users);
  acts.append(syncBtn);
  if (canManage) acts.append(editBtn);
  const more = makeMailDisclosure('Diğer işlemler', 'mail-options mail-account-more');
  const secondary = document.createElement('div');
  secondary.className = 'mail-account-actions';
  secondary.append(procBtn, testBtn);
  if (canManage) secondary.append(modeBtn, delBtn);
  const archiveStats = document.createElement('p');
  archiveStats.className = 'mail-account-stats';
  archiveStats.textContent = 'Aramaya hazırlanan ileti: ' + number(st.vectorized_messages || 0);
  more.append(secondary, archiveStats);
  const styleDisc = buildMailAccountStylePanel(acc, canManage, expandedStyleAccIds);
  card.append(acts, styleDisc, more);
  host.append(card);
 });
}

function formatTenderDeadline(isoStr) {
 if (!isoStr) return 'Belirtilmemiş';
 try {
  const dt = new Date(isoStr);
  if (Number.isNaN(dt.getTime())) return String(isoStr);
  return dt.toLocaleString('tr-TR', {
   day: '2-digit',
   month: '2-digit',
   year: 'numeric',
   hour: '2-digit',
   minute: '2-digit'
  });
 } catch {
  return String(isoStr);
 }
}

function formatTenderDeadlineInput(isoStr) {
 if (!isoStr) return '';
 try {
  const dt = new Date(isoStr);
  if (Number.isNaN(dt.getTime())) return String(isoStr);
  const pad = n => String(n).padStart(2, '0');
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
 } catch {
  return '';
 }
}

const mailTenderReplyLabels = {
 no_draft: 'Taslak yok',
 draft_ready: 'Taslak hazır',
 draft_failed: 'Gönderim hatası',
 sent: 'Gönderildi'
};

async function openOrCreateTenderDraft(item, triggerBtn = null) {
 if (!item) return;
 if (item.draft_id && item.reply_status === 'draft_ready') {
  if ($('mail-drafts-status-filter')) $('mail-drafts-status-filter').value = 'pending_approval';
  if ($('mail-drafts-account-filter')) $('mail-drafts-account-filter').value = '';
  goToMailTab('drafts');
  await refreshMailAssistant().catch(() => {});
  const card = document.querySelector(`#mail-drafts-list details[data-draft="${CSS.escape(String(item.draft_id))}"]`);
  if (card) {
   card.open = true;
   card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }
  return;
 }
 if (!item.source_message_id) return;
 const prevTxt = triggerBtn ? triggerBtn.textContent : '';
 if (triggerBtn) {
  triggerBtn.disabled = true;
  triggerBtn.textContent = 'Hazırlanıyor…';
 }
 try {
  const selectedModel = mailState.defaultDraftModel || $('mail-draft-model-select')?.value || '';
  const res = await api(`/api/mail/messages/${encodeURIComponent(item.source_message_id)}/draft`, { draft_model: selectedModel });
  if (['draft_created', 'existing_draft', 'auto_sent'].includes(res.action)) {
   const sent = res.action === 'auto_sent';
   if ($('mail-drafts-status-filter')) $('mail-drafts-status-filter').value = sent ? 'auto_sent' : 'pending_approval';
   if ($('mail-drafts-account-filter')) $('mail-drafts-account-filter').value = '';
   setInlineFeedback($('mail-global-feedback'), sent ? 'Teklif yanıtı otomatik gönderildi.' : 'Teklif yanıt taslağı incelemeye hazır.', 'ok');
   goToMailTab('drafts');
   await refreshMailAssistant();
   const createdId = res.draft?.id || item.draft_id;
   if (createdId) {
    const card = document.querySelector(`#mail-drafts-list details[data-draft="${CSS.escape(String(createdId))}"]`);
    if (card) {
     card.open = true;
     card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
   }
  } else {
   setInlineFeedback($('mail-global-feedback'), res.reason || 'Bu ileti için taslak oluşturulamadı.', 'error');
   await refreshMailAssistant();
  }
 } catch (err) {
  setInlineFeedback($('mail-global-feedback'), err.message || 'Taslak üretilemedi.', 'error');
 } finally {
  if (triggerBtn) {
   triggerBtn.disabled = false;
   triggerBtn.textContent = prevTxt || 'Taslak Oluştur';
  }
 }
}

function renderMailUrgentBanner(summary) {
 const host = $('mail-tender-urgent-banner');
 if (!host) return;
 const urgentList = Array.isArray(summary?.urgent_items) ? summary.urgent_items : [];
 if (!urgentList.length) {
  host.replaceChildren();
  host.hidden = true;
  return;
 }
 host.hidden = false;
 host.replaceChildren();

 const head = document.createElement('div');
 head.className = 'mail-urgent-banner-head';

 const titleWrap = document.createElement('div');
 titleWrap.className = 'mail-urgent-banner-title';
 const badge = document.createElement('span');
 badge.className = 'mail-badge is-danger';
 badge.textContent = `Acil İhale Uyarısı · ${number(summary.urgent_count || urgentList.length)}`;
 const desc = document.createElement('strong');
 desc.textContent = 'Son teklif tarihine 48 saatten az kalan veya geciken yanıtlanmamış ihaleler var';
 titleWrap.append(badge, desc);

 const openRadarBtn = document.createElement('button');
 openRadarBtn.type = 'button';
 openRadarBtn.className = 'button secondary small-cta';
 openRadarBtn.textContent = 'İhale Radarına Git';
 openRadarBtn.addEventListener('click', () => {
  if ($('mail-tenders-status-filter')) $('mail-tenders-status-filter').value = 'urgent';
  goToMailTab('tenders');
  refreshMailAssistant().catch(() => {});
 });

 head.append(titleWrap, openRadarBtn);
 host.append(head);

 const list = document.createElement('div');
 list.className = 'mail-urgent-banner-list';
 urgentList.slice(0, 3).forEach(u => {
  const row = document.createElement('div');
  row.className = 'mail-urgent-banner-item';

  const info = document.createElement('div');
  info.className = 'mail-urgent-banner-info';
  const proj = document.createElement('strong');
  proj.textContent = u.project_name || '(Proje)';
  const meta = document.createElement('span');
  meta.className = 'muted small';
  const metaParts = [u.company_name, u.countdown_label, mailTenderReplyLabels[u.reply_status] || u.reply_status].filter(Boolean);
  meta.textContent = metaParts.join(' · ');
  info.append(proj, meta);

  const act = document.createElement('button');
  act.type = 'button';
  act.className = 'button mail-primary small-cta';
  act.textContent = (u.draft_id && u.reply_status === 'draft_ready') ? 'Taslağı İncele' : 'Taslak Oluştur';
  act.addEventListener('click', () => openOrCreateTenderDraft(u, act));

  row.append(info, act);
  list.append(row);
 });
 host.append(list);
}

function renderMailTenders(tenders, summary) {
 const sumHost = $('mail-tenders-summary');
 const host = $('mail-tenders-list');
 if (!host) return;

 if (sumHost) {
  if (summary && (Number(summary.total_active || 0) > 0 || Number(summary.submitted_count || 0) > 0 || Number(summary.dismissed_count || 0) > 0)) {
   sumHost.hidden = false;
   sumHost.replaceChildren();
   const chips = [
    { label: `Aktif: ${number(summary.total_active || 0)}`, cls: '' },
    { label: `Acil (≤48 sa): ${number(summary.urgent_count || 0)}`, cls: Number(summary.urgent_count || 0) > 0 ? 'is-danger' : '' },
    { label: `Taslak yok: ${number(summary.no_draft_count || 0)}`, cls: Number(summary.no_draft_count || 0) > 0 ? 'is-pending' : '' },
    { label: `Taslak hazır: ${number(summary.draft_ready_count || 0)}`, cls: Number(summary.draft_ready_count || 0) > 0 ? 'is-auto' : '' },
    { label: `Gönderildi: ${number(summary.submitted_count || 0)}`, cls: 'is-sent' }
   ];
   chips.forEach(c => sumHost.append(makeMailBadge(c.label, c.cls)));
  } else {
   sumHost.replaceChildren();
   sumHost.hidden = true;
  }
 }

 const expanded = new Set(Array.from(host.querySelectorAll('details[open][data-tender-edit]'), el => el.dataset.tenderEdit));
 host.replaceChildren();
 if (!Array.isArray(tenders) || !tenders.length) {
  if (!mailState.accounts.length) {
   renderMailEmpty(host, 'Henüz bağlı hesap yok', 'Hesap bağlandığında gelen ihale ve teklif talepleri burada takip edilir.', true);
  } else {
   renderMailEmpty(host, 'Bu görünümde ihale kaydı yok', 'Filtreyi değiştirebilir veya gelen kutusunu yeniden tarayabilirsiniz.');
  }
  return;
 }

 tenders.forEach(t => {
  const card = document.createElement('article');
  card.className = 'mail-item mail-tender-card' + (t.is_urgent_alert ? ' is-urgent' : '');
  card.dataset.tenderId = String(t.id);

  const topGrid = document.createElement('div');
  topGrid.className = 'mail-tender-grid';

  // 1) Proje / Firma
  const colProj = document.createElement('div');
  colProj.className = 'mail-tender-col mail-tender-col-project';
  const projTitle = document.createElement('strong');
  projTitle.className = 'mail-tender-project';
  projTitle.textContent = t.project_name || t.subject || '(Proje adı yok)';
  const compMeta = document.createElement('span');
  compMeta.className = 'mail-tender-company';
  const senderStr = t.sender_name && t.sender_email ? `${t.sender_name} (${t.sender_email})` : (t.sender_email || t.sender_name || '');
  compMeta.textContent = [t.company_name, senderStr].filter(Boolean).join(' · ');
  const accLine = document.createElement('span');
  accLine.className = 'admin-row-sub';
  const recLbl = t.received_at ? `Geliş: ${formatShortTime(t.received_at)}` : '';
  const accListTxt = (Array.isArray(t.account_emails) && t.account_emails.length)
   ? t.account_emails.join(', ')
   : (t.account_email || '');
  accLine.textContent = [accListTxt, recLbl].filter(Boolean).join(' · ');
  colProj.append(projTitle, compMeta, accLine);

  // 2) İş Kalemleri
  const colWork = document.createElement('div');
  colWork.className = 'mail-tender-col mail-tender-col-work';
  const workLbl = document.createElement('span');
  workLbl.className = 'mail-tender-col-label';
  workLbl.textContent = 'İş kalemleri';
  const workRow = document.createElement('div');
  workRow.className = 'mail-tender-work-row';
  const wItems = Array.isArray(t.work_items) && t.work_items.length ? t.work_items : ['Genel Teklif'];
  wItems.forEach(w => {
   const chip = document.createElement('span');
   chip.className = 'mail-work-chip';
   chip.textContent = w;
   workRow.append(chip);
  });
  colWork.append(workLbl, workRow);

  // 3) Son Teklif Tarihi (geri sayım)
  const colDeadline = document.createElement('div');
  colDeadline.className = 'mail-tender-col mail-tender-col-deadline';
  const dlLbl = document.createElement('span');
  dlLbl.className = 'mail-tender-col-label';
  dlLbl.textContent = 'Son teklif tarihi';
  const dlDate = document.createElement('strong');
  dlDate.className = 'mail-tender-deadline-date';
  dlDate.textContent = formatTenderDeadline(t.deadline_at);
  const dlBadge = document.createElement('span');
  const dlStateCls = t.deadline_state === 'overdue'
   ? 'is-overdue'
   : (t.deadline_state === 'urgent' ? 'is-urgent' : (t.deadline_state === 'upcoming' ? 'is-upcoming' : 'is-none'));
  dlBadge.className = 'mail-deadline-badge ' + dlStateCls;
  dlBadge.textContent = t.countdown_label || 'Son tarih belirtilmemiş';
  colDeadline.append(dlLbl, dlDate, dlBadge);

  // 4) Durum
  const colStatus = document.createElement('div');
  colStatus.className = 'mail-tender-col mail-tender-col-status';
  const stLbl = document.createElement('span');
  stLbl.className = 'mail-tender-col-label';
  stLbl.textContent = 'Durum';
  const stBadges = document.createElement('div');
  stBadges.className = 'mail-badges-row';
  const rClass = t.reply_status === 'sent'
   ? 'is-sent'
   : (t.reply_status === 'draft_ready' ? 'is-auto' : (t.reply_status === 'draft_failed' ? 'is-danger' : 'is-pending'));
  let rLabel = mailTenderReplyLabels[t.reply_status] || t.reply_status;
  if (t.reply_status === 'sent' && (t.replied_by_name || t.replied_by_email)) {
   rLabel = `${rLabel} (${t.replied_by_name || t.replied_by_email})`;
  }
  stBadges.append(makeMailBadge(rLabel, rClass));
  if (t.is_urgent_alert) stBadges.append(makeMailBadge('Acil', 'is-danger'));
  if (t.effective_bucket === 'dismissed') stBadges.append(makeMailBadge('Takip Dışı', ''));
  if (t.account_is_shared) stBadges.append(makeMailBadge('Ortak Hesap', 'is-auto'));
  colStatus.append(stLbl, stBadges);

  topGrid.append(colProj, colWork, colDeadline, colStatus);
  card.append(topGrid);

  if (t.notes) {
   const noteLine = document.createElement('p');
   noteLine.className = 'mail-tender-note muted small';
   noteLine.textContent = `Not: ${t.notes}`;
   card.append(noteLine);
  }

  // Aksiyonlar
  const acts = document.createElement('div');
  acts.className = 'mail-account-actions';

  if (t.effective_bucket === 'active') {
   const primaryBtn = document.createElement('button');
   primaryBtn.type = 'button';
   primaryBtn.className = 'button mail-primary small-cta';
   primaryBtn.textContent = (t.reply_status === 'draft_ready' && t.draft_id) ? 'Taslağı İncele' : 'Taslak Oluştur';
   primaryBtn.addEventListener('click', () => openOrCreateTenderDraft(t, primaryBtn));
   acts.append(primaryBtn);

   const sentBtn = document.createElement('button');
   sentBtn.type = 'button';
   sentBtn.className = 'button secondary small-cta';
   sentBtn.textContent = 'Gönderildi İşaretle';
   sentBtn.addEventListener('click', async () => {
    sentBtn.disabled = true;
    try {
     await api(`/api/mail/tenders/${encodeURIComponent(t.id)}`, { manual_status: 'submitted' }, 'PATCH');
     setInlineFeedback($('mail-global-feedback'), `${t.project_name} için teklif gönderildi olarak işaretlendi.`, 'ok');
     await refreshMailAssistant();
    } catch (err) {
     setInlineFeedback($('mail-global-feedback'), err.message || 'Durum güncellenemedi.', 'error');
     sentBtn.disabled = false;
    }
   });
   acts.append(sentBtn);

   const dismissBtn = document.createElement('button');
   dismissBtn.type = 'button';
   dismissBtn.className = 'button secondary small-cta';
   dismissBtn.textContent = 'Takip Dışı';
   dismissBtn.addEventListener('click', async () => {
    dismissBtn.disabled = true;
    try {
     await api(`/api/mail/tenders/${encodeURIComponent(t.id)}`, { manual_status: 'dismissed' }, 'PATCH');
     setInlineFeedback($('mail-global-feedback'), `${t.project_name} takip dışı bırakıldı.`, 'ok');
     await refreshMailAssistant();
    } catch (err) {
     setInlineFeedback($('mail-global-feedback'), err.message || 'Durum güncellenemedi.', 'error');
     dismissBtn.disabled = false;
    }
   });
   acts.append(dismissBtn);
  } else {
   const reopenBtn = document.createElement('button');
   reopenBtn.type = 'button';
   reopenBtn.className = 'button secondary small-cta';
   reopenBtn.textContent = 'Tekrar Aktifleştir';
   reopenBtn.addEventListener('click', async () => {
    reopenBtn.disabled = true;
    try {
     await api(`/api/mail/tenders/${encodeURIComponent(t.id)}`, { manual_status: '' }, 'PATCH');
     setInlineFeedback($('mail-global-feedback'), `${t.project_name} tekrar aktif ihale takibine alındı.`, 'ok');
     await refreshMailAssistant();
    } catch (err) {
     setInlineFeedback($('mail-global-feedback'), err.message || 'Durum güncellenemedi.', 'error');
     reopenBtn.disabled = false;
    }
   });
   acts.append(reopenBtn);
  }
  card.append(acts);

  // Tarih / Not Düzenle & E-posta özeti
  const editDisc = makeMailDisclosure('Tarih / Not Düzenle & E-posta Özeti', 'mail-options mail-tender-edit');
  editDisc.dataset.tenderEdit = String(t.id);
  editDisc.open = expanded.has(String(t.id));

  if (t.snippet || t.subject) {
   const snipBox = document.createElement('div');
   snipBox.className = 'mail-orig-box';
   const sMeta = document.createElement('div');
   sMeta.className = 'mail-orig-meta';
   sMeta.textContent = `Konu: ${t.subject || ''}`;
   const sBody = document.createElement('div');
   sBody.className = 'mail-orig-body';
   sBody.textContent = t.snippet || '';
   snipBox.append(sMeta, sBody);
   editDisc.append(snipBox);
  }

  const editForm = document.createElement('div');
  editForm.className = 'mail-tender-edit-grid';

  const dlWrap = document.createElement('div');
  const dlInLbl = document.createElement('label');
  const dlInput = document.createElement('input');
  dlInput.id = `mail-tender-${t.id}-deadline`;
  dlInLbl.htmlFor = dlInput.id;
  dlInLbl.textContent = 'Son teklif tarihi (GG.AA.YYYY SS:DD veya YYYY-AA-GG SS:DD)';
  dlInput.type = 'text';
  dlInput.placeholder = '16.12.2026 18:00';
  dlInput.value = formatTenderDeadlineInput(t.deadline_at);
  dlWrap.append(dlInLbl, dlInput);

  const noteWrap = document.createElement('div');
  const noteLbl = document.createElement('label');
  const noteInput = document.createElement('input');
  noteInput.id = `mail-tender-${t.id}-notes`;
  noteLbl.htmlFor = noteInput.id;
  noteLbl.textContent = 'Takip notu';
  noteInput.type = 'text';
  noteInput.placeholder = 'Örn. Keşif metrajları kontrol edilecek';
  noteInput.value = t.notes || '';
  noteWrap.append(noteLbl, noteInput);

  editForm.append(dlWrap, noteWrap);

  const editActs = document.createElement('div');
  editActs.className = 'mail-account-actions';
  const saveEditBtn = document.createElement('button');
  saveEditBtn.type = 'button';
  saveEditBtn.className = 'button secondary small-cta';
  saveEditBtn.textContent = 'Bilgileri Kaydet';
  saveEditBtn.addEventListener('click', async () => {
   saveEditBtn.disabled = true;
   try {
    const payload = { notes: noteInput.value.trim() };
    const dlVal = dlInput.value.trim();
    if (dlVal) payload.deadline_at = dlVal;
    else if (t.deadline_at) payload.clear_deadline = true;
    await api(`/api/mail/tenders/${encodeURIComponent(t.id)}`, payload, 'PATCH');
    setInlineFeedback($('mail-global-feedback'), 'İhale bilgileri güncellendi.', 'ok');
    await refreshMailAssistant();
   } catch (err) {
    setInlineFeedback($('mail-global-feedback'), err.message || 'İhale bilgileri kaydedilemedi.', 'error');
   } finally {
    saveEditBtn.disabled = false;
   }
  });
  editActs.append(saveEditBtn);

  editDisc.append(editForm, editActs);
  card.append(editDisc);
  host.append(card);
 });
}

function ensureMailAutoRefresh() {
 if (mailState.autoRefreshTimer) return;
 mailState.autoRefreshTimer = setInterval(() => {
  if (!canAccessArchive()) {
   stopMailAutoRefresh();
   return;
  }
  if (document.body.dataset.screen !== 'mail' || document.hidden) return;
  refreshMailAssistant(undefined, { background: true }).catch(() => {});
 }, 30000);
}

async function refreshMailAssistant(signal, { background = false } = {}) {
 if (!canAccessArchive()) return;
 ensureMailAutoRefresh();
 const stFilter = $('mail-drafts-status-filter')?.value || 'pending_approval';
 const drAcc = $('mail-drafts-account-filter')?.value || '';
 const tnStatus = $('mail-tenders-status-filter')?.value || 'active';
 const tnAcc = $('mail-tenders-account-filter')?.value || '';
 const hiAcc = $('mail-history-account-filter')?.value || '';
 const hiFolder = $('mail-history-folder-filter')?.value || 'all';

 const draftQs = new URLSearchParams({ status: stFilter });
 if (drAcc) draftQs.set('account_id', drAcc);
 const tenderQs = new URLSearchParams({ status: tnStatus });
 if (tnAcc) tenderQs.set('account_id', tnAcc);
 const msgQs = new URLSearchParams({ folder_role: hiFolder, limit: '80' });
 if (hiAcc) msgQs.set('account_id', hiAcc);

 const get = path => api(path,undefined,undefined,{signal});
 const [overview, accounts, drafts, tenderRadar, messages, googleCfg] = await Promise.all([
  get('/api/mail/overview'),
  get('/api/mail/accounts'),
  get('/api/mail/drafts?' + draftQs.toString()),
  get('/api/mail/tenders?' + tenderQs.toString()).catch(() => ({ items: [], summary: null })),
  mailState.searchResults ? Promise.resolve(mailState.searchResults) : get('/api/mail/messages?' + msgQs.toString()),
  get('/api/mail/google/oauth/config').catch(() => null)
 ]);

 mailState.overview = overview;
 mailState.defaultDraftModel = String(overview?.default_draft_model || '');
 mailState.accounts = Array.isArray(accounts) ? accounts : [];
 mailState.drafts = Array.isArray(drafts) ? drafts : [];
 mailState.tenders = Array.isArray(tenderRadar?.items) ? tenderRadar.items : [];
 mailState.tenderSummary = tenderRadar?.summary || null;
 if (!mailState.searchResults) mailState.messages = Array.isArray(messages) ? messages : [];
 if (googleCfg) mailState.googleOAuth = googleCfg;

 renderMailOverview(mailState.overview);
 renderMailUrgentBanner(mailState.tenderSummary);
 syncMailModelSelectors();
 renderGoogleOAuthConfig(mailState.googleOAuth);
 populateMailAccountSelectFilters(mailState.accounts);
 renderMailAccounts(mailState.accounts);

 const activeEl = document.activeElement;
 const editingDrafts = background && $('mail-drafts-list')?.contains(activeEl);
 const editingTenders = background && $('mail-tenders-list')?.contains(activeEl);
 if (!editingDrafts) renderMailDrafts(mailState.drafts);
 if (!editingTenders) renderMailTenders(mailState.tenders, mailState.tenderSummary);
 renderMailMessages(mailState.searchResults || mailState.messages, Boolean(mailState.searchResults));
}

const mailTabs = Array.from(document.querySelectorAll('[data-mail-tab]'));
mailTabs.forEach((tab, index) => {
 tab.addEventListener('click', () => switchMailTab(tab.dataset.mailTab));
 tab.addEventListener('keydown', event => {
  const target = {
   ArrowLeft: (index + mailTabs.length - 1) % mailTabs.length,
   ArrowRight: (index + 1) % mailTabs.length,
   Home: 0,
   End: mailTabs.length - 1
  }[event.key];
  if (target === undefined) return;
  event.preventDefault();
  goToMailTab(mailTabs[target].dataset.mailTab);
 });
});
$('mail-setup-btn')?.addEventListener('click', () => goToMailTab('accounts'));
$('mail-google-mode')?.addEventListener('change', event => {
 $('mail-google-auto-warning').hidden = event.target.value !== 'auto_reply';
});
$('mail-refresh-btn')?.addEventListener('click', () => {
 setInlineFeedback($('mail-global-feedback'), '');
 refreshMailAssistant().catch(err => setInlineFeedback($('mail-global-feedback'), err.message, 'error'));
});
$('mail-sync-all-btn')?.addEventListener('click', async () => {
 const btn = $('mail-sync-all-btn');
 if (!mailState.accounts.length) {
  switchMailTab('accounts');
  setInlineFeedback($('mail-global-feedback'), 'Önce en az bir e-posta hesabı bağlayın.', 'error');
  return;
 }
 if (btn) { btn.disabled = true; btn.textContent = 'Taranıyor…'; }
 try {
  let totalSynced = 0;
  for (const acc of mailState.accounts) {
   const res = await api(`/api/mail/accounts/${encodeURIComponent(acc.id)}/sync`, { process_new: true });
   totalSynced += Number(res.synced_count || 0);
  }
  setInlineFeedback($('mail-global-feedback'), `Tüm hesaplar tarandı (${number(totalSynced)} yeni ileti işlendi).`, 'ok');
  await refreshMailAssistant();
 } catch (err) {
  setInlineFeedback($('mail-global-feedback'), err.message || 'Hesap taraması başarısız.', 'error');
 } finally {
  if (btn) { btn.disabled = false; btn.textContent = 'Tüm hesapları tara'; }
 }
});
function refreshMailFromControls() {
 refreshMailAssistant().catch(err => setInlineFeedback($('mail-global-feedback'), err.message, 'error'));
}

function clearMailSearch() {
 $('mail-memory-query').value = '';
 $('mail-memory-clear-btn').hidden = true;
 $('mail-history-folder-filter').hidden = false;
 mailState.searchResults = null;
 refreshMailFromControls();
}

const mailSenderExclusions = $('mail-sender-exclusions');
const mailExclusionsForm = $('mail-exclusions-form');
const mailExclusionsInput = $('mail-exclusions-email');
const mailExclusionsList = $('mail-exclusions-list');
const mailExclusionsFeedback = $('mail-exclusions-feedback');
const mailExclusionsUrl = '/api/mail/draft-sender-exclusions';
let mailExclusionsRequest = null;

function resetMailSenderExclusions() {
 mailExclusionsRequest?.abort();
 if (!mailSenderExclusions) return;
 mailSenderExclusions.open = false;
 mailExclusionsForm.reset();
 mailExclusionsForm.querySelector('button').disabled = true;
 mailExclusionsList.replaceChildren();
 $('mail-exclusions-scope').textContent = '';
 setInlineFeedback(mailExclusionsFeedback, '');
}

function renderMailSenderExclusions(data) {
 $('mail-exclusions-scope').textContent = data.scope === 'global'
  ? 'Eklediğiniz adresler tüm kullanıcılar için geçerlidir.'
  : 'Eklediğiniz adresler yalnız sizin yanıt taslaklarınız için geçerlidir.';
 mailExclusionsList.replaceChildren();
 if (!data.addresses.length) {
  const item = document.createElement('li');
  item.className = 'muted small';
  item.textContent = 'Henüz adres eklenmedi.';
  mailExclusionsList.append(item);
 }
 for (const address of data.addresses) {
  const item = document.createElement('li');
  const text = document.createElement('span');
  text.textContent = address;
  const remove = document.createElement('button');
  remove.type = 'button';
  remove.className = 'button secondary';
  remove.textContent = 'Kaldır';
  remove.setAttribute('aria-label', `${address} için engeli kaldır`);
  remove.addEventListener('click', () => updateMailSenderExclusions({ sender_email: address, enabled: false }));
  item.append(text, remove);
  mailExclusionsList.append(item);
 }
}

async function updateMailSenderExclusions(change) {
 mailExclusionsRequest?.abort();
 if (!mailSenderExclusions.open) return;
 const request = new AbortController();
 mailExclusionsRequest = request;
 const submit = mailExclusionsForm.querySelector('button');
 submit.disabled = true;
 mailExclusionsList.querySelectorAll('button').forEach(button => { button.disabled = true; });
 setInlineFeedback(mailExclusionsFeedback, '');
 try {
  const data = await api(mailExclusionsUrl, change, undefined, { signal: request.signal });
  if (request.signal.aborted) return;
  renderMailSenderExclusions(data);
  if (change) {
   if (change.enabled) mailExclusionsInput.value = '';
   setInlineFeedback(mailExclusionsFeedback, change.enabled ? 'Adres eklendi.' : 'Adres kaldırıldı.', 'ok');
   mailExclusionsInput.focus();
  }
  submit.disabled = false;
 } catch (err) {
  if (request.signal.aborted) return;
  setInlineFeedback(mailExclusionsFeedback, err.message || 'Taslak engel listesi yüklenemedi.', 'error');
  if (change) {
   submit.disabled = false;
   mailExclusionsList.querySelectorAll('button').forEach(button => { button.disabled = false; });
  }
 }
}

mailSenderExclusions?.addEventListener('toggle', () => {
 if (mailSenderExclusions.open) updateMailSenderExclusions();
 else mailExclusionsRequest?.abort();
});
mailExclusionsForm?.addEventListener('submit', event => {
 event.preventDefault();
 updateMailSenderExclusions({ sender_email: mailExclusionsInput.value.trim(), enabled: true });
});

$('mail-draft-model-select')?.addEventListener('change', async event => {
 const sel = event.currentTarget;
 const nextModel = sel.value || '';
 sel.disabled = true;
 setMailModelSettingsFeedback('');
 try {
  const res = await api('/api/mail/model', { draft_model: nextModel, apply_to_accounts: true });
  mailState.defaultDraftModel = String(res.default_draft_model || nextModel || '');
  syncMailModelSelectors();
  const lbl = formatMailModelLabel(mailState.defaultDraftModel);
  const okMsg = `E-posta yanıt modeli güncellendi: ${lbl}`;
  setMailModelSettingsFeedback(okMsg, false);
  setInlineFeedback($('mail-global-feedback'), okMsg, 'ok');
  notice(okMsg);
  if (document.body.dataset.screen === 'mail') {
   await refreshMailAssistant().catch(() => {});
  }
 } catch (err) {
  const errMsg = err.message || 'E-posta yanıt modeli güncellenemedi.';
  setMailModelSettingsFeedback(errMsg, true);
  setInlineFeedback($('mail-global-feedback'), errMsg, 'error');
  notice(errMsg, true);
  sel.value = mailState.defaultDraftModel || '';
 } finally {
  sel.disabled = false;
 }
});
$('mail-drafts-status-filter')?.addEventListener('change', refreshMailFromControls);
$('mail-drafts-account-filter')?.addEventListener('change', refreshMailFromControls);
$('mail-tenders-status-filter')?.addEventListener('change', refreshMailFromControls);
$('mail-tenders-account-filter')?.addEventListener('change', refreshMailFromControls);
$('mail-tenders-rescan-btn')?.addEventListener('click', async () => {
 const btn = $('mail-tenders-rescan-btn');
 const acc = $('mail-tenders-account-filter')?.value || null;
 if (btn) { btn.disabled = true; btn.textContent = 'Taranıyor…'; }
 try {
  const res = await api('/api/mail/tenders/scan', { account_id: acc, force: true });
  setInlineFeedback(
   $('mail-global-feedback'),
   `İhale radarı tarandı: ${number(res.scanned_count || 0)} gelen ileti incelendi, ${number(res.detected_count || 0)} teklif talebi eşleşti.`,
   'ok'
  );
  await refreshMailAssistant();
 } catch (err) {
  setInlineFeedback($('mail-global-feedback'), err.message || 'İhale taraması başarısız.', 'error');
 } finally {
  if (btn) { btn.disabled = false; btn.textContent = 'İhaleleri yeniden tara'; }
 }
});
$('mail-history-account-filter')?.addEventListener('change', () => {
 if (mailState.searchResults) $('mail-memory-search-form').requestSubmit();
 else refreshMailFromControls();
});
$('mail-history-folder-filter')?.addEventListener('change', refreshMailFromControls);

$('mail-memory-search-form')?.addEventListener('submit', async event => {
 event.preventDefault();
 const q = ($('mail-memory-query')?.value || '').trim();
 const acc = $('mail-history-account-filter')?.value || null;
 if (!q) {
  clearMailSearch();
  return;
 }
 const btn = $('mail-memory-search-btn');
 if (btn) btn.disabled = true;
 try {
  const hits = await api('/api/mail/search', { query: q, account_id: acc || null, top_k: 15 });
  mailState.searchResults = Array.isArray(hits) ? hits : [];
  $('mail-memory-clear-btn').hidden = false;
  $('mail-history-folder-filter').hidden = true;
  renderMailMessages(mailState.searchResults, true);
 } catch (err) {
  setInlineFeedback($('mail-global-feedback'), err.message || 'Bellekte arama yapılamadı.', 'error');
 } finally {
  if (btn) btn.disabled = false;
 }
});
$('mail-memory-clear-btn')?.addEventListener('click', clearMailSearch);

$('mail-acc-provider')?.addEventListener('change', updateMailProviderFields);
$('mail-acc-mode')?.addEventListener('change', updateMailProviderFields);
$('mail-acc-is-shared')?.addEventListener('change', event => {
 event.currentTarget.dataset.userTouched = '1';
 updateMailSharedForwardControl();
});
$('mail-acc-email')?.addEventListener('input', event => {
 const editing = Boolean(($('mail-acc-id')?.value || '').trim());
 const sh = $('mail-acc-is-shared');
 if (!editing && sh && !sh.dataset.userTouched) {
  sh.checked = isMailSharedAddressHint(event.currentTarget.value);
  updateMailSharedForwardControl();
 }
});
$('mail-google-is-shared')?.addEventListener('change', event => {
 event.currentTarget.dataset.userTouched = '1';
});
$('mail-google-login-hint')?.addEventListener('input', event => {
 const sh = $('mail-google-is-shared');
 if (sh && !sh.dataset.userTouched) {
  sh.checked = isMailSharedAddressHint(event.currentTarget.value);
 }
});
$('mail-account-reset-btn')?.addEventListener('click', resetMailAccountForm);

$('mail-account-sync-options')?.addEventListener('invalid', event => {
 event.currentTarget.open = true;
}, true);

$('mail-account-form')?.addEventListener('submit', async event => {
 event.preventDefault();
 const fb = $('mail-account-feedback');
 const btn = $('mail-account-save-btn');
 setInlineFeedback(fb, '');
 const prov = $('mail-acc-provider')?.value || 'gmail_app';
 const accId = ($('mail-acc-id')?.value || '').trim() || undefined;
 const rawFwd = ($('mail-acc-shared-forwards')?.value || '').trim();
 const fwdList = rawFwd
  ? rawFwd.split(/[,;\n]+/).map(x => x.trim().toLowerCase()).filter(Boolean)
  : [];
 const isShared = Boolean($('mail-acc-is-shared')?.checked);
 const payload = {
  id: accId,
  provider_type: prov,
  email_address: ($('mail-acc-email')?.value || '').trim(),
  display_name: ($('mail-acc-display-name')?.value || '').trim(),
  automation_mode: $('mail-acc-mode')?.value || 'draft_approval',
  enabled: Boolean($('mail-acc-enabled')?.checked),
  sync_limit: Number($('mail-acc-sync-limit')?.value || 500),
  poll_interval_sec: Number($('mail-acc-poll-interval')?.value || 120),
  is_shared: isShared,
  ignore_forwarded_shared: isShared ? false : Boolean($('mail-acc-ignore-shared-forwards')?.checked ?? true),
  shared_forward_addresses: fwdList
 };
 if (!accId && mailState.defaultDraftModel) {
  payload.draft_model = mailState.defaultDraftModel;
 }
 if (prov !== 'google_workspace_oauth') {
  const pw = $('mail-acc-password')?.value || '';
  const usr = ($('mail-acc-username')?.value || '').trim();
  if (pw) payload.password = pw;
  if (usr) payload.username = usr;
 }
 if (prov === 'imap_smtp') {
  payload.imap_host = ($('mail-acc-imap-host')?.value || '').trim();
  payload.imap_port = Number($('mail-acc-imap-port')?.value || 993);
  payload.imap_security = $('mail-acc-imap-security')?.value || 'ssl';
  payload.smtp_host = ($('mail-acc-smtp-host')?.value || '').trim();
  payload.smtp_port = Number($('mail-acc-smtp-port')?.value || 465);
  payload.smtp_security = $('mail-acc-smtp-security')?.value || 'ssl';
 }
 if (prov === 'google_workspace_oauth') {
  const cid = ($('mail-acc-oauth-client-id')?.value || '').trim();
  const csec = ($('mail-acc-oauth-client-secret')?.value || '').trim();
  const rtok = ($('mail-acc-oauth-refresh-token')?.value || '').trim();
  if (cid) payload.oauth_client_id = cid;
  if (csec) payload.oauth_client_secret = csec;
  if (rtok) payload.oauth_refresh_token = rtok;
 }
 if (btn) btn.disabled = true;
 try {
  await api('/api/mail/accounts', payload);
  resetMailAccountForm();
  setInlineFeedback($('mail-global-feedback'), 'E-posta hesabı kaydedildi.', 'ok');
  $('mail-tab-accounts-btn')?.focus();
  await refreshMailAssistant();
 } catch (err) {
  setInlineFeedback(fb, err.message || 'Hesap kaydedilemedi.', 'error');
 } finally {
  if (btn) btn.disabled = false;
 }
});
updateMailProviderFields();
renderGoogleOAuthConfig(null);

$('mail-google-open-settings-btn')?.addEventListener('click', () => {
 openAdminDialog('oauth').catch(() => {});
});

$('mail-google-copy-redirect-btn')?.addEventListener('click', async () => {
 const txt = ($('mail-google-redirect-uri')?.textContent || '').trim();
 const fb = $('mail-google-admin-feedback');
 if (!txt) return;
 try {
  await navigator.clipboard.writeText(txt);
  setInlineFeedback(fb, 'Yönlendirme adresi panoya kopyalandı.', 'ok');
 } catch {
  setInlineFeedback(fb, 'Kopyalanamadı; adresi seçip Ctrl+C ile kopyalayabilirsiniz.', 'error');
 }
});

$('mail-google-admin-form')?.addEventListener('submit', async event => {
 event.preventDefault();
 const fb = $('mail-google-admin-feedback');
 const btn = $('mail-google-admin-save-btn');
 const cid = ($('mail-google-admin-client-id')?.value || '').trim();
 const csec = ($('mail-google-admin-client-secret')?.value || '').trim();
 setInlineFeedback(fb, '');
 if (!cid) {
  setInlineFeedback(fb, 'Kurumsal Client ID gereklidir.', 'error');
  return;
 }
 if (btn) btn.disabled = true;
 try {
  const payload = { client_id: cid };
  if (csec) payload.client_secret = csec;
  const cfg = await api('/api/mail/google/oauth/config', payload);
  mailState.googleOAuth = cfg;
  if ($('mail-google-admin-client-secret')) $('mail-google-admin-client-secret').value = '';
  renderGoogleOAuthConfig(cfg);
  setInlineFeedback(fb, 'Kurumsal Google Workspace OAuth2 kimliği kaydedildi. Tüm kullanıcılar artık tek tıkla bağlanabilir.', 'ok');
 } catch (err) {
  setInlineFeedback(fb, err.message || 'Kurumsal kimlik kaydedilemedi.', 'error');
 } finally {
  if (btn) btn.disabled = false;
 }
});

$('mail-google-admin-clear-btn')?.addEventListener('click', async () => {
 if (!window.confirm('Kayıtlı kurumsal Google Workspace OAuth2 kimliğini kaldırmak istiyor musunuz?')) return;
 const fb = $('mail-google-admin-feedback');
 const btn = $('mail-google-admin-clear-btn');
 if (btn) btn.disabled = true;
 try {
  const cfg = await api('/api/mail/google/oauth/config', null, 'DELETE');
  mailState.googleOAuth = cfg;
  if ($('mail-google-admin-client-id')) $('mail-google-admin-client-id').value = '';
  if ($('mail-google-admin-client-secret')) $('mail-google-admin-client-secret').value = '';
  renderGoogleOAuthConfig(cfg);
  setInlineFeedback(fb, 'Kurumsal Google Workspace OAuth2 kimliği kaldırıldı.', 'ok');
 } catch (err) {
  setInlineFeedback(fb, err.message || 'Kurumsal kimlik kaldırılamadı.', 'error');
 } finally {
  if (btn) btn.disabled = false;
 }
});

$('mail-google-connect-btn')?.addEventListener('click', async () => {
 const btn = $('mail-google-connect-btn');
 const fb = $('mail-google-feedback');
 const fallbackBox = $('mail-google-popup-fallback');
 const fallbackLink = $('mail-google-fallback-link');
 setInlineFeedback(fb, '');
 if (fallbackBox) fallbackBox.hidden = true;

 const hasGlobal = Boolean(mailState.googleOAuth && mailState.googleOAuth.configured);
 if (!hasGlobal) {
  if (isAdminUser() || Boolean(state.auth?.permissions?.can_manage_users)) {
   setInlineFeedback(fb, 'Önce Ayarlar → Google Mail Entegrasyonu bölümünden kurumsal Google Client ID ve Client Secret bilgisini kaydedin.', 'error');
  } else {
   setInlineFeedback(fb, 'Kurumsal Google bağlantısı henüz yöneticiniz tarafından etkinleştirilmemiş. Yöneticinizden Ayarlar → Google Mail Entegrasyonu kurulumunu yapmasını isteyin.', 'error');
  }
  return;
 }

 const w = 540, h = 680;
 const left = Math.max(40, Math.round((window.screenX || 0) + ((window.outerWidth || 1000) - w) / 2));
 const top = Math.max(40, Math.round((window.screenY || 0) + ((window.outerHeight || 800) - h) / 2));
 let popup = null;
 try {
  popup = window.open('about:blank', 'iz_google_mail_oauth', `popup=yes,width=${w},height=${h},left=${left},top=${top},resizable=yes,scrollbars=yes`);
 } catch {
  popup = null;
 }

 if (btn) btn.disabled = true;
 stopActiveGoogleOAuthFlow();

 try {
  const payload = {
   automation_mode: $('mail-google-mode')?.value || 'draft_approval',
   login_hint: ($('mail-google-login-hint')?.value || '').trim(),
   draft_model: mailState.defaultDraftModel || '',
   sync_limit: Number($('mail-acc-sync-limit')?.value || 500),
   poll_interval_sec: Number($('mail-acc-poll-interval')?.value || 120),
   is_shared: Boolean($('mail-google-is-shared')?.checked)
  };

  const startRes = await api('/api/mail/google/oauth/start', payload);
  const flowId = startRes.flow_id;
  const authUrl = startRes.auth_url;

  if (popup && !popup.closed) {
   popup.location.href = authUrl;
   setInlineFeedback(fb, 'Google oturum açma penceresi açıldı; izin verdikten sonra hesabınız otomatik bağlanacak…', 'ok');
  } else {
   if (fallbackLink) fallbackLink.href = authUrl;
   if (fallbackBox) fallbackBox.hidden = false;
   setInlineFeedback(fb, 'Açılır pencere engellendi; aşağıdaki "Google Giriş Sayfasını Aç" düğmesini kullanabilirsiniz.', 'error');
  }

  let settled = false;
  let closeGraceTicks = 0;
  const finish = async (ok, email, msg) => {
   if (settled) return;
   settled = true;
   stopActiveGoogleOAuthFlow();
   if (btn) btn.disabled = false;
   if (fallbackBox) fallbackBox.hidden = true;
   if (ok) {
    const shGoogle = $('mail-google-is-shared');
    if (shGoogle) {
     shGoogle.checked = false;
     delete shGoogle.dataset.userTouched;
    }
    const label = email ? `${email} Google hesabı bağlandı!` : 'Google hesabı başarıyla bağlandı!';
    setInlineFeedback(fb, msg || label, 'ok');
    setInlineFeedback($('mail-global-feedback'), `${label} Geçmiş taramasını başlatabilirsiniz.`, 'ok');
    await refreshMailAssistant().catch(() => {});
   } else {
    setInlineFeedback(fb, msg || 'Google bağlantısı tamamlanamadı.', 'error');
   }
  };

  const handlePayload = data => {
   if (!data || data.type !== 'iz_mail_oauth_done') return;
   if (data.flowId && data.flowId !== flowId) return;
   finish(data.status === 'ok', data.email || '', data.message || '');
  };

  const onMessage = event => {
   if (event.origin !== window.location.origin) return;
   handlePayload(event.data);
  };
  window.addEventListener('message', onMessage);

  let bc = null;
  try {
   if (typeof BroadcastChannel === 'function') {
    bc = new BroadcastChannel('iz_mail_oauth');
    bc.onmessage = ev => handlePayload(ev.data);
   }
  } catch {
   bc = null;
  }

  let ticks = 0;
  const pollTimer = setInterval(async () => {
   if (settled) return;
   ticks += 1;
   if (ticks > 300) {
    finish(false, '', 'Google OAuth2 bağlantısı zaman aşımına uğradı.');
    return;
   }
   try {
    const st = await api(`/api/mail/google/oauth/status/${encodeURIComponent(flowId)}`);
    if (st.status === 'completed') {
     const em = (st.account && st.account.email_address) || '';
     finish(true, em, em ? `${em} hesabı bağlandı.` : '');
     return;
    }
    if (st.status === 'error') {
     finish(false, '', st.error || 'Google yetkilendirmesi başarısız oldu.');
     return;
    }
   } catch {}
   if (popup && popup.closed) {
    closeGraceTicks += 1;
    if (closeGraceTicks >= 2) {
     finish(false, '', 'Google oturum penceresi bağlantı tamamlanmadan kapatıldı.');
    }
   }
  }, 1200);

  mailState.activeOAuthFlow = { flowId, pollTimer, bc, onMessage, popup };
 } catch (err) {
  if (popup && !popup.closed) {
   try { popup.close(); } catch {}
  }
  if (btn) btn.disabled = false;
  setInlineFeedback(fb, err.message || 'Google oturum akışı başlatılamadı.', 'error');
 }
});

function setVoiceModelsFeedback(message, isError = false) {
 const el = $('voice-models-feedback');
 if (!el) return;
 if (!message) {
  el.hidden = true;
  el.textContent = '';
  el.classList.remove('is-error');
  return;
 }
 el.hidden = false;
 el.textContent = userFacingIssue(message);
 el.classList.toggle('is-error', Boolean(isError));
}

function voiceBadgeInfo(st) {
 const code = String(st?.state || 'missing');
 if (code === 'ready' || code === 'speaking') return { text: 'Hazır', cls: 'tag is-ready' };
 if (code === 'downloading') return { text: 'İndiriliyor…', cls: 'tag is-active' };
 if (code === 'loading') return { text: 'Yükleniyor…', cls: 'tag is-active' };
 if (code === 'error') return { text: 'Hata', cls: 'tag is-error' };
 return { text: 'Kurulu Değil', cls: 'tag' };
}

function normalizeVoiceGender(raw) {
 return String(raw || '').toLowerCase() === 'male' ? 'male' : 'female';
}

function syncVoiceGenderButtons(gender) {
 const g = normalizeVoiceGender(gender);
 document.querySelectorAll('[data-voice-gender]').forEach(btn => {
  const active = btn.dataset.voiceGender === g;
  btn.classList.toggle('is-active', active);
  btn.setAttribute('aria-checked', String(active));
 });
 const sub = $('settings-voice-gender-sub');
 if (sub) {
  sub.textContent = g === 'male' ? 'Erkek sesi seçili' : 'Kadın sesi seçili';
 }
}

function applyVoiceStatusPayload(data) {
 if (!data || typeof data !== 'object') return;
 if (data.tts) voiceState.tts = data.tts;
 if (data.stt) voiceState.stt = data.stt;
 const serverVoice = data.tts_voice || data.tts?.voice_gender;
 if (serverVoice) {
  voiceState.ttsVoice = normalizeVoiceGender(serverVoice);
  try { localStorage.setItem('iz_tts_voice', voiceState.ttsVoice); } catch {}
 }
}

function renderVoiceModelsUI() {
 const tts = voiceState.tts || {};
 const stt = voiceState.stt || {};
 const ttsState = String(tts.state || 'missing');
 const sttState = String(stt.state || 'missing');
 const activeVoice = normalizeVoiceGender(tts.voice_gender || voiceState.ttsVoice);
 voiceState.ttsVoice = activeVoice;
 syncVoiceGenderButtons(activeVoice);

 const ttsTitle = $('voice-tts-title');
 const ttsMeta = $('voice-tts-meta');
 if (activeVoice === 'male') {
  if (ttsTitle) ttsTitle.textContent = 'Clarvia TTS · Türkçe Erkek Sesi';
  if (ttsMeta) ttsMeta.textContent = 'Doğal Türkçe erkek sesi · CPU · ~20 MB';
 } else if (tts.backend === 'clarvia') {
  if (ttsTitle) ttsTitle.textContent = 'Clarvia TTS · Türkçe Kadın Sesi';
  if (ttsMeta) ttsMeta.textContent = 'Asistan yanıtlarını seslendirir · CPU · ~20 MB';
 } else {
  if (ttsTitle) ttsTitle.textContent = 'EMA Lightning · Türkçe Kadın Sesi';
  if (ttsMeta) ttsMeta.textContent = 'Asistan yanıtlarını ve taslakları seslendirir · CPU · ~34 MB';
 }

 const sumBadge = $('voice-models-summary-badge');
 if (sumBadge) {
  const readyCount = (ttsState === 'ready' || ttsState === 'speaking' ? 1 : 0) + (sttState === 'ready' ? 1 : 0);
  if (['downloading', 'loading'].includes(ttsState) || ['downloading', 'loading'].includes(sttState)) {
   sumBadge.textContent = 'Hazırlanıyor…';
   sumBadge.className = 'tag is-active';
  } else if (readyCount === 2) {
   sumBadge.textContent = 'Tümü Hazır';
   sumBadge.className = 'tag is-ready';
  } else if (readyCount === 1) {
   sumBadge.textContent = '1 / 2 Hazır';
   sumBadge.className = 'tag';
  } else {
   sumBadge.textContent = 'İndirilmedi';
   sumBadge.className = 'tag';
  }
 }

 const applyCard = (prefix, info) => {
  const st = String(info.state || 'missing');
  const badgeEl = $(`${prefix}-badge`);
  const statusEl = $(`${prefix}-status-text`);
  const dlBtn = $(`${prefix}-download-btn`);
  const delBtn = $(`${prefix}-delete-btn`);
  const bInfo = voiceBadgeInfo(info);
  if (badgeEl) {
   badgeEl.textContent = bInfo.text;
   badgeEl.className = bInfo.cls;
  }
  if (statusEl) {
   statusEl.textContent = info.message || '';
  }
  const busy = st === 'downloading' || st === 'loading';
  const installed = Boolean(info.installed) || st === 'ready' || st === 'speaking';
  if (dlBtn) {
   dlBtn.hidden = st === 'ready' || st === 'speaking';
   dlBtn.disabled = busy;
   dlBtn.textContent = busy
    ? (st === 'downloading' ? 'İndiriliyor…' : 'Yükleniyor…')
    : (st === 'error' ? 'Tekrar Dene' : 'Modeli İndir');
  }
  if (delBtn) {
   delBtn.hidden = !installed || busy;
   delBtn.disabled = busy || st === 'speaking';
  }
 };

 applyCard('voice-tts', tts);
 applyCard('voice-stt', stt);

 const settingsSub = $('settings-voice-models-sub');
 if (settingsSub) {
  const vLbl = activeVoice === 'male' ? 'Erkek' : 'Kadın';
  if (!canAccessArchive()) {
   settingsSub.textContent = 'Kurulum için giriş gerektirir';
  } else if (ttsState === 'ready' && sttState === 'ready') {
   settingsSub.textContent = `Sesli okuma (${vLbl}) ve dikte hazır`;
  } else if (ttsState === 'ready' || ttsState === 'speaking') {
   settingsSub.textContent = `Sesli okuma (${vLbl}) hazır · Dikte kurulu değil`;
  } else if (sttState === 'ready') {
   settingsSub.textContent = `Dikte hazır · Sesli okuma (${vLbl}) kurulu değil`;
  } else if (ttsState === 'downloading' || sttState === 'downloading') {
   settingsSub.textContent = 'Model indiriliyor…';
  } else {
   settingsSub.textContent = `Sesli okuma (${vLbl}) ve mikrofon dikte kurulumu`;
  }
 }

 const micBtn = $('voice-mic-btn');
 if (micBtn) {
  const isRec = Boolean(voiceState.dictation && voiceState.dictation.targetEl === $('query'));
  micBtn.classList.toggle('is-recording', isRec);
  micBtn.classList.toggle('is-needs-setup', !isRec && sttState !== 'ready' && sttState !== 'downloading' && sttState !== 'loading');
  micBtn.setAttribute('aria-pressed', String(isRec));
  if (isRec) {
   micBtn.title = 'Dikteyi durdur';
   micBtn.setAttribute('aria-label', 'Dikteyi durdur');
  } else if (sttState === 'downloading' || sttState === 'loading') {
   micBtn.title = stt.message || 'Dikte modeli hazırlanıyor…';
  } else if (sttState !== 'ready') {
   micBtn.title = 'Sesle yazmak için dikte modelini kurun';
  } else {
   micBtn.title = 'Sesle yaz (Dikte)';
   micBtn.setAttribute('aria-label', 'Sesle yaz');
  }
 }
 updateComposerSubmitState();
}

function scheduleVoiceStatusPoll() {
 const busy = ['downloading', 'loading'].includes(String(voiceState.tts?.state || '')) ||
  ['downloading', 'loading'].includes(String(voiceState.stt?.state || ''));
 if (busy && !voiceState.pollTimer) {
  voiceState.pollTimer = setInterval(() => {
   refreshVoiceModelsStatus().catch(() => {});
  }, 1100);
 } else if (!busy && voiceState.pollTimer) {
  clearInterval(voiceState.pollTimer);
  voiceState.pollTimer = null;
 }
}

async function refreshVoiceModelsStatus() {
 const data = await api('/api/voice/status');
 applyVoiceStatusPayload(data);
 renderVoiceModelsUI();
 scheduleVoiceStatusPoll();
 return data;
}

async function setVoiceGenderPreference(gender) {
 const g = normalizeVoiceGender(gender);
 voiceState.ttsVoice = g;
 try { localStorage.setItem('iz_tts_voice', g); } catch {}
 syncVoiceGenderButtons(g);
 setVoiceModelsFeedback('');
 if (canAccessArchive()) {
  try {
   const res = await api('/api/voice/preferences', { tts_voice: g }, 'PUT');
   applyVoiceStatusPayload(res);
  } catch (err) {
   const msg = err?.message || 'Ses tercihi kaydedilemedi.';
   setVoiceModelsFeedback(msg, true);
   notice(msg, true);
  }
 }
 renderVoiceModelsUI();
 scheduleVoiceStatusPoll();
}

async function startVoiceModelDownload(role) {
 if (!canAccessArchive()) {
  openAuthDialog('Ses modellerini indirmek için giriş yapın.');
  return;
 }
 const endpoint = role === 'tts' ? '/api/voice/tts/download' : '/api/voice/stt/download';
 const body = role === 'tts' ? { voice: normalizeVoiceGender(voiceState.ttsVoice) } : {};
 setVoiceModelsFeedback('');
 try {
  const res = await api(endpoint, body);
  applyVoiceStatusPayload(res);
  renderVoiceModelsUI();
  scheduleVoiceStatusPoll();
  setVoiceModelsFeedback(role === 'tts' ? 'Sesli okuma modeli indirme/yükleme başlatıldı…' : 'Dikte modeli indirme/yükleme başlatıldı…');
 } catch (err) {
  const msg = err.message || 'Model indirilemedi.';
  setVoiceModelsFeedback(msg, true);
  notice(msg, true);
 }
}

async function removeVoiceModel(role) {
 const label = role === 'tts'
  ? (voiceState.ttsVoice === 'male' ? 'Clarvia TTS (Erkek Sesli Okuma)' : (voiceState.tts?.backend === 'clarvia' ? 'Clarvia TTS (Sesli Okuma)' : 'EMA Lightning (Sesli Okuma)'))
  : 'Mihu Turkish STT (Dikte)';
 if (!window.confirm(`${label} modelini yerel depodan kaldırmak istiyor musunuz?`)) return;
 const endpoint = role === 'tts' ? '/api/voice/tts/model' : '/api/voice/stt/model';
 setVoiceModelsFeedback('');
 try {
  const res = await api(endpoint, null, 'DELETE');
  applyVoiceStatusPayload(res);
  renderVoiceModelsUI();
  setVoiceModelsFeedback(`${label} kaldırıldı.`);
 } catch (err) {
  const msg = err.message || 'Model kaldırılamadı.';
  setVoiceModelsFeedback(msg, true);
  notice(msg, true);
 }
}

$('voice-tts-download-btn')?.addEventListener('click', () => startVoiceModelDownload('tts'));
$('voice-stt-download-btn')?.addEventListener('click', () => startVoiceModelDownload('stt'));
$('voice-tts-delete-btn')?.addEventListener('click', () => removeVoiceModel('tts'));
$('voice-stt-delete-btn')?.addEventListener('click', () => removeVoiceModel('stt'));
document.querySelectorAll('[data-voice-gender]').forEach(btn => {
 btn.addEventListener('click', () => setVoiceGenderPreference(btn.dataset.voiceGender));
});
syncVoiceGenderButtons(voiceState.ttsVoice);

function openVoiceAudioContext() {
 try {
  const AudioEngine = window.AudioContext || window.webkitAudioContext;
  if (!AudioEngine) return null;
  voiceState.audioContext ||= new AudioEngine();
  voiceState.audioContext.resume().catch(() => {});
  return voiceState.audioContext;
 } catch {
  return null;
 }
}

function scheduleVoiceAudioChunk(session, context, bytes, sampleRate) {
 const samples = context.createBuffer(1, bytes.length / 2, sampleRate);
 const data = samples.getChannelData(0);
 const pcm = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
 for (let i = 0; i < data.length; i++) {
  data[i] = pcm.getInt16(i * 2, true) / 32768;
 }
 const source = context.createBufferSource();
 source.buffer = samples;
 source.connect(context.destination);
 const now = context.currentTime;
 const when = session.endTime > now + 0.003 ? session.endTime : now + 0.025;
 session.endTime = when + samples.duration;
 session.sources.add(source);
 session.finished = new Promise(resolve => {
  source.onended = () => {
   source.disconnect();
   session.sources.delete(source);
   resolve();
  };
 });
 source.start(when);
}

async function readVoiceAudioStream(response, session, context, sampleRate) {
 if (!response.body) return [new Uint8Array(await response.arrayBuffer())];
 const reader = response.body.getReader();
 const parts = [];
 let previousByte;
 try {
  while (true) {
   const { done, value } = await reader.read();
   if (done) break;
   if (!value || !value.length) continue;
   parts.push(value);
   let bytes = value;
   if (previousByte !== undefined) {
    bytes = new Uint8Array(value.length + 1);
    bytes[0] = previousByte;
    bytes.set(value, 1);
   }
   const evenLength = bytes.length - (bytes.length % 2);
   previousByte = evenLength < bytes.length ? bytes[evenLength] : undefined;
   if (context && evenLength && !session.controller.signal.aborted) {
    scheduleVoiceAudioChunk(session, context, bytes.subarray(0, evenLength), sampleRate);
   }
  }
 } finally {
  reader.releaseLock();
 }
 if (previousByte !== undefined) throw new Error('Ses akışı eksik geldi.');
 return parts;
}

function makeVoiceWavBlob(parts, sampleRate) {
 const length = parts.reduce((sum, part) => sum + part.length, 0);
 if (!length || length % 2) throw new Error('Geçerli ses verisi alınamadı.');
 const header = new Uint8Array(44);
 const writeTag = (position, tag) => header.set(new TextEncoder().encode(tag), position);
 const fields = new DataView(header.buffer);
 writeTag(0, 'RIFF');
 fields.setUint32(4, 36 + length, true);
 writeTag(8, 'WAVEfmt ');
 fields.setUint32(16, 16, true);
 fields.setUint16(20, 1, true);
 fields.setUint16(22, 1, true);
 fields.setUint32(24, sampleRate, true);
 fields.setUint32(28, sampleRate * 2, true);
 fields.setUint16(32, 2, true);
 fields.setUint16(34, 16, true);
 writeTag(36, 'data');
 fields.setUint32(40, length, true);
 return new Blob([header, ...parts], { type: 'audio/wav' });
}

function createSpeakSvgIcon(kind) {
 if (kind === 'stop') {
  return createSvgIcon(
   [{ tag: 'rect', x: 6, y: 6, width: 12, height: 12, rx: 2, fill: 'currentColor', stroke: 'none' }],
   '0 0 24 24',
   16
  );
 }
 return createSvgIcon(
  [
   { tag: 'polygon', points: '11 5 6 9 2 9 2 15 6 15 11 19 11 5' },
   'M15.54 8.46a5 5 0 0 1 0 7.07',
   'M19.07 4.93a10 10 0 0 1 0 14.14',
  ],
  '0 0 24 24',
  17
 );
}

function setSpeakButtonVisual(btn, mode) {
 if (!btn) return;
 const isLabelBtn = btn.dataset?.voiceLabel === '1';
 if (mode === 'loading' || mode === 'speaking') {
  btn.classList.toggle('is-loading', mode === 'loading');
  btn.classList.toggle('is-speaking', mode === 'speaking');
  btn.setAttribute('aria-pressed', 'true');
  btn.title = 'Okumayı durdur';
  btn.setAttribute('aria-label', 'Okumayı durdur');
  if (isLabelBtn) {
   btn.textContent = mode === 'loading' ? 'Hazırlanıyor…' : 'Okumayı durdur';
  } else {
   btn.replaceChildren(createSpeakSvgIcon('stop'));
  }
 } else {
  btn.classList.remove('is-loading', 'is-speaking');
  btn.setAttribute('aria-pressed', 'false');
  btn.title = btn.dataset?.idleTitle || 'Sesli oku';
  btn.setAttribute('aria-label', btn.dataset?.idleAria || 'Yanıtı sesli oku');
  if (isLabelBtn) {
   btn.textContent = btn.dataset.idleLabel || 'Sesli oku';
  } else {
   btn.replaceChildren(createSpeakSvgIcon('speaker'));
  }
 }
}

async function stopVoicePlayback() {
 const session = voiceState.playback;
 const audioEl = $('voice-tts-audio');
 if (session) {
  try { session.controller.abort(); } catch {}
  for (const src of session.sources) {
   try { src.stop(); } catch {}
  }
  setSpeakButtonVisual(session.button, 'idle');
  voiceState.playback = null;
 }
 if (audioEl) {
  try { audioEl.pause(); } catch {}
  audioEl.hidden = true;
 }
 if (voiceState.audioUrl) {
  try { URL.revokeObjectURL(voiceState.audioUrl); } catch {}
  voiceState.audioUrl = '';
 }
}

async function voiceToggleSpeak(rawText, triggerBtn) {
 const text = String(rawText || '').trim();
 if (!text) {
  notice('Seslendirilecek metin bulunamadı.', true);
  return;
 }
 if (voiceState.playback && voiceState.playback.button === triggerBtn) {
  await stopVoicePlayback();
  return;
 }
 if (voiceState.playback) {
  await stopVoicePlayback();
  await new Promise(r => setTimeout(r, 120));
 }
 await refreshVoiceModelsStatus().catch(() => {});
 const ttsState = String(voiceState.tts?.state || 'missing');
 if (ttsState === 'missing' || ttsState === 'error') {
  if (canAccessArchive()) {
   notice('Sesli okuma için önce ses modelini Model Yönetimi ekranından indirin.', true);
   openModelManager({ focusSection: 'voice-models' }).catch(() => {});
  } else {
   openAuthDialog('Sesli okuma modelini indirmek için giriş yapın.');
  }
  return;
 }
 if (ttsState === 'downloading' || ttsState === 'loading') {
  notice(voiceState.tts?.message || 'Sesli okuma modeli hazırlanıyor, lütfen bekleyin.');
  return;
 }
 if (voiceState.dictation) {
  await stopVoiceDictation({ skipFocus: true }).catch(() => {});
 }

 if (triggerBtn && !triggerBtn.dataset.idleTitle) {
  triggerBtn.dataset.idleTitle = triggerBtn.title || 'Sesli oku';
  triggerBtn.dataset.idleAria = triggerBtn.getAttribute('aria-label') || 'Yanıtı sesli oku';
 }
 const context = openVoiceAudioContext();
 const session = {
  controller: new AbortController(),
  endTime: 0,
  sources: new Set(),
  finished: null,
  button: triggerBtn
 };
 voiceState.playback = session;
 setSpeakButtonVisual(triggerBtn, 'loading');
 const audioEl = $('voice-tts-audio');
 if (audioEl) {
  try { audioEl.pause(); } catch {}
  audioEl.hidden = true;
 }
 if (voiceState.audioUrl) {
  try { URL.revokeObjectURL(voiceState.audioUrl); } catch {}
  voiceState.audioUrl = '';
 }

 try {
  const resp = await fetch('/api/voice/tts/stream', {
   method: 'POST',
   headers: { 'Content-Type': 'application/json' },
   body: JSON.stringify({
    text: text.slice(0, 12000),
    voice: normalizeVoiceGender(voiceState.ttsVoice)
   }),
   signal: session.controller.signal
  });
  if (!resp.ok) {
   let msg = 'Sesli okuma başlatılamadı.';
   try {
    const errBody = await resp.json();
    msg = errBody?.detail || errBody?.error || msg;
   } catch {}
   throw new Error(msg);
  }
  const sampleRate = Number(resp.headers.get('X-Audio-Sample-Rate'));
  if (!Number.isInteger(sampleRate) || sampleRate < 8000 || sampleRate > 96000) {
   throw new Error('Geçersiz ses akışı biçimi.');
  }
  setSpeakButtonVisual(triggerBtn, 'speaking');
  const streamContext = context?.state === 'running' ? context : null;
  const parts = await readVoiceAudioStream(resp, session, streamContext, sampleRate);
  voiceState.audioUrl = URL.createObjectURL(makeVoiceWavBlob(parts, sampleRate));
  if (audioEl) audioEl.src = voiceState.audioUrl;
  if (session.finished) {
   await session.finished;
  } else if (audioEl && !session.controller.signal.aborted) {
   audioEl.hidden = false;
   await new Promise(resolve => {
    audioEl.onended = () => {
     audioEl.hidden = true;
     resolve();
    };
    audioEl.play().catch(() => resolve());
   });
  }
 } catch (err) {
  if (!session.controller.signal.aborted) {
   notice(err?.message || 'Sesli okuma sırasında hata oluştu.', true);
  }
 } finally {
  if (voiceState.playback === session) {
   voiceState.playback = null;
  }
  setSpeakButtonVisual(triggerBtn, 'idle');
  refreshVoiceModelsStatus().catch(() => {});
 }
}

function joinDictatedText(prefix, finalText, partialText) {
 const spoken = [finalText, partialText].filter(Boolean).join(' ').trim();
 if (!spoken) return prefix;
 if (!prefix) return spoken;
 return /\s$/.test(prefix) ? `${prefix}${spoken}` : `${prefix} ${spoken}`;
}

function setMicStatusBar(session, message, kind = '') {
 const box = session?.statusBox || $('voice-mic-status');
 const txt = session?.statusText || $('voice-mic-status-text');
 if (!box || !txt) return;
 if (!message) {
  box.hidden = true;
  box.classList.remove('is-recording', 'is-error');
  txt.textContent = '';
  return;
 }
 box.hidden = false;
 box.classList.toggle('is-recording', kind === 'recording');
 box.classList.toggle('is-error', kind === 'error');
 txt.textContent = message;
}

function syncDictationTargetValue(session, finalText, partialText) {
 const el = session?.targetEl;
 if (!el) return;
 el.value = joinDictatedText(session.prefix, finalText, partialText);
 el.dispatchEvent(new Event('input', { bubbles: true }));
}

function queueVoiceMicrophoneAudio(session, pcmBytes) {
 if (!session.id || session.closing || session.queued >= 8) return;
 session.queued += 1;
 session.pending = session.pending.then(async () => {
  if (!session.id || session.closing) return;
  try {
   const resp = await fetch('/api/voice/dictation/audio', {
    method: 'POST',
    headers: { 'Content-Type': 'application/octet-stream', 'X-Dictation-Session': session.id },
    body: pcmBytes
   });
   const data = await resp.json().catch(() => ({}));
   if (!resp.ok) throw new Error(data?.detail || data?.error || 'Mikrofon verisi işlenemedi.');
   syncDictationTargetValue(session, data.final || '', data.partial || '');
  } catch (err) {
   session.error ||= err?.message || 'Ses yazıya çevrilemedi.';
   stopVoiceDictation({ skipFocus: true });
  }
 }).finally(() => {
  session.queued = Math.max(0, session.queued - 1);
 });
}

async function stopVoiceDictation(options = {}) {
 const session = voiceState.dictation;
 if (!session || session.closing) return;
 session.closing = true;
 setMicStatusBar(session, session.id ? 'Son sözcükler tamamlanıyor…' : '', 'recording');
 if (session.button && session.button !== $('voice-mic-btn')) {
  session.button.classList.remove('is-active');
  session.button.textContent = session.idleBtnLabel || 'Sesle yaz';
 }
 try {
  if (session.source) {
   try { session.source.disconnect(); } catch {}
  }
  if (session.node) {
   if (session.node.port) {
    await new Promise(resolve => {
     const timer = setTimeout(resolve, 600);
     session.flushed = () => {
      clearTimeout(timer);
      resolve();
     };
     try { session.node.port.postMessage('flush'); } catch {
      clearTimeout(timer);
      resolve();
     }
    });
   } else {
    session.node.onaudioprocess = null;
   }
   try { session.node.disconnect(); } catch {}
  }
  await session.pending.catch(() => {});
  if (session.id) {
   const resp = await fetch('/api/voice/dictation/stop', {
    method: 'POST',
    headers: { 'X-Dictation-Session': session.id }
   });
   const data = await resp.json().catch(() => ({}));
   if (resp.ok) {
    syncDictationTargetValue(session, data.final || '', data.partial || '');
   } else if (!session.error) {
    session.error = data?.detail || 'Dikte sonlandırılamadı.';
   }
  }
 } catch (err) {
  session.error ||= err?.message || 'Dikte durdurulurken hata oluştu.';
 } finally {
  try { session.media?.getTracks().forEach(t => t.stop()); } catch {}
  if (session.context) {
   await session.context.close().catch(() => {});
  }
  const errMsg = session.error || '';
  const targetEl = session.targetEl;
  voiceState.dictation = null;
  if (targetEl) {
   targetEl.readOnly = false;
   if (!options?.skipFocus) {
    try { targetEl.focus(); } catch {}
   }
  }
  if (errMsg) {
   setMicStatusBar(session, errMsg, 'error');
   notice(errMsg, true);
  } else {
   setMicStatusBar(session, '', '');
  }
  renderVoiceModelsUI();
 }
}

async function toggleVoiceDictationForTarget(targetEl, options = {}) {
 if (!targetEl) return;
 if (voiceState.dictation) {
  const sameTarget = voiceState.dictation.targetEl === targetEl;
  await stopVoiceDictation({ skipFocus: !sameTarget });
  if (sameTarget) return;
 }
 if (voiceState.playback) {
  await stopVoicePlayback();
 }
 await refreshVoiceModelsStatus().catch(() => {});
 const sttState = String(voiceState.stt?.state || 'missing');
 if (sttState === 'missing' || sttState === 'error') {
  if (canAccessArchive()) {
   notice('Sesle yazmak için önce Mihu Turkish STT modelini Model Yönetimi ekranından indirin.', true);
   openModelManager({ focusSection: 'voice-models' }).catch(() => {});
  } else {
   openAuthDialog('Dikte modelini indirmek için giriş yapın.');
  }
  return;
 }
 if (sttState === 'downloading' || sttState === 'loading') {
  notice(voiceState.stt?.message || 'Dikte modeli hazırlanıyor, lütfen bekleyin.');
  return;
 }

 const session = {
  targetEl,
  button: options.button || $('voice-mic-btn'),
  idleBtnLabel: (options.button && options.button.textContent) || 'Sesle yaz',
  statusBox: options.statusBox || $('voice-mic-status'),
  statusText: options.statusText || $('voice-mic-status-text'),
  prefix: targetEl.value,
  pending: Promise.resolve(),
  queued: 0,
  closing: false,
  error: ''
 };
 voiceState.dictation = session;
 targetEl.readOnly = true;
 if (session.button && session.button !== $('voice-mic-btn')) {
  session.button.classList.add('is-active');
  session.button.textContent = 'Durdur';
 }
 setMicStatusBar(session, 'Mikrofon izni bekleniyor…', 'recording');
 renderVoiceModelsUI();

 try {
  if (!window.isSecureContext) {
   throw new Error('Canlı mikrofon kaydı tarayıcı güvenliği gereği yalnızca HTTPS (https://) veya localhost/127.0.0.1 üzerinden çalışır.');
  }
  if (!navigator.mediaDevices?.getUserMedia) {
   throw new Error('Bu tarayıcı canlı mikrofon kaydını desteklemiyor.');
  }
  const AudioEngine = window.AudioContext || window.webkitAudioContext;
  if (!AudioEngine) {
   throw new Error('Tarayıcı Web Audio motorunu desteklemiyor.');
  }
  session.context = new AudioEngine();
  session.context.resume().catch(() => {});
  session.media = await navigator.mediaDevices.getUserMedia({
   audio: { channelCount: 1, echoCancellation: true },
   video: false
  });
  setMicStatusBar(session, 'Mikrofon açılıyor…', 'recording');
  if (window.AudioWorkletNode && session.context.audioWorklet) {
   await session.context.audioWorklet.addModule('/static/microphone-worklet.js');
   session.node = new AudioWorkletNode(session.context, 'microphone-pcm', {
    channelCount: 1,
    channelCountMode: 'explicit'
   });
   session.node.port.onmessage = ({ data }) => {
    if (data === 'flushed') session.flushed?.();
    else queueVoiceMicrophoneAudio(session, data);
   };
   session.node.onprocessorerror = () => {
    session.error = 'Mikrofon sesi alınamadı. Tekrar deneyin.';
    stopVoiceDictation();
   };
  } else if (typeof session.context.createScriptProcessor === 'function') {
   session.node = session.context.createScriptProcessor(4096, 1, 1);
   session.node.onaudioprocess = ev => {
    if (!session.id || session.closing) return;
    const input = ev.inputBuffer?.getChannelData(0);
    if (!input || !input.length) return;
    const pcm = new ArrayBuffer(input.length * 2);
    const view = new DataView(pcm);
    for (let i = 0; i < input.length; i++) {
     const v = Math.max(-1, Math.min(1, input[i]));
     view.setInt16(i * 2, v < 0 ? v * 32768 : v * 32767, true);
    }
    queueVoiceMicrophoneAudio(session, pcm);
   };
  } else {
   throw new Error('Bu tarayıcı canlı mikrofon işleme özelliğini desteklemiyor.');
  }
  const started = await api('/api/voice/dictation/start', { sample_rate: session.context.sampleRate });
  session.id = started.session;
  session.source = session.context.createMediaStreamSource(session.media);
  session.source.connect(session.node);
  session.node.connect(session.context.destination);
  session.media.getAudioTracks().forEach(track => {
   track.addEventListener('ended', () => stopVoiceDictation(), { once: true });
  });
  setMicStatusBar(session, 'Dinleniyor… Konuştukça metin görünecek. Bitirmek için mikrofon simgesine tekrar basın.', 'recording');
 } catch (err) {
  const friendlyMap = {
   NotAllowedError: 'Mikrofon izni verilmedi. Tarayıcıdan izin verip tekrar deneyin.',
   NotFoundError: 'Kullanılabilir mikrofon bulunamadı.',
   NotReadableError: 'Mikrofon başka bir uygulama tarafından kullanılıyor veya açılamadı.'
  };
  session.error = friendlyMap[err?.name] || err?.message || 'Mikrofon başlatılamadı.';
  await stopVoiceDictation();
 }
}

window.addEventListener('keydown', event => {
 if (event.key === 'Escape' && voiceState.dictation) {
  stopVoiceDictation();
 }
});

window.addEventListener('pagehide', () => {
 const session = voiceState.dictation;
 try { session?.media?.getTracks().forEach(track => track.stop()); } catch {}
 if (session?.id) {
  fetch('/api/voice/dictation/stop', {
   method: 'POST',
   headers: { 'X-Dictation-Session': session.id },
   keepalive: true
  }).catch(() => {});
 }
});

/* ============================================================================
   ŞİFRE YÖNETİCİSİ (KASA)
   ============================================================================ */
const vaultState = {
 entries: [],
 stats: { total: 0, document_count: 0, shared_count: 0, private_count: 0 },
 categories: [],
 docChoices: [],
 revealed: {},
 editingId: null,
 searchTimer: null
};

function resetVaultState() {
 vaultState.entries = [];
 vaultState.stats = { total: 0, document_count: 0, shared_count: 0, private_count: 0 };
 vaultState.docChoices = [];
 vaultState.revealed = {};
 vaultState.editingId = null;
 if (vaultState.searchTimer) {
  clearTimeout(vaultState.searchTimer);
  vaultState.searchTimer = null;
 }
 closeVaultForm(true);
 setInlineFeedback($('vault-global-feedback'), '');
 setInlineFeedback($('vault-form-feedback'), '');
}

function updateVaultKpis() {
 const s = vaultState.stats || {};
 if ($('vault-kpi-total')) $('vault-kpi-total').textContent = number(s.total || 0);
 if ($('vault-kpi-docs')) $('vault-kpi-docs').textContent = number(s.document_count || 0);
 if ($('vault-kpi-shared')) $('vault-kpi-shared').textContent = number(s.shared_count || 0);
}

function populateVaultDocChoices(choices) {
 const dl = $('vault-doc-choices');
 if (!dl) return;
 dl.replaceChildren();
 const seen = new Set();
 (Array.isArray(choices) ? choices : []).forEach(c => {
  const name = String(c?.file_name || c?.title || '').trim();
  if (!name || seen.has(name)) return;
  seen.add(name);
  const opt = document.createElement('option');
  opt.value = name;
  if (c?.relative_path && c.relative_path !== name) {
   opt.label = c.relative_path;
  }
  dl.append(opt);
 });
}

function openVaultFormForCreate() {
 vaultState.editingId = null;
 if ($('vault-entry-id')) $('vault-entry-id').value = '';
 if ($('vault-form-heading')) $('vault-form-heading').textContent = 'Yeni Şifre Kaydı';
 if ($('vault-title-input')) $('vault-title-input').value = '';
 if ($('vault-category-select')) $('vault-category-select').value = 'document';
 if ($('vault-target-input')) $('vault-target-input').value = '';
 if ($('vault-username-input')) $('vault-username-input').value = '';
 const pwdInput = $('vault-password-input');
 if (pwdInput) {
  pwdInput.value = '';
  pwdInput.type = 'password';
  pwdInput.required = true;
  pwdInput.placeholder = 'Şifreyi girin';
 }
 if ($('vault-form-pwd-toggle')) $('vault-form-pwd-toggle').textContent = 'Göster';
 if ($('vault-password-hint')) $('vault-password-hint').textContent = '*';
 if ($('vault-url-input')) $('vault-url-input').value = '';
 if ($('vault-notes-input')) $('vault-notes-input').value = '';
 if ($('vault-shared-check')) $('vault-shared-check').checked = false;
 if ($('vault-save-btn')) $('vault-save-btn').textContent = 'Şifreyi Kaydet';
 setInlineFeedback($('vault-form-feedback'), '');
 const card = $('vault-form-card');
 if (card) {
  card.hidden = false;
  card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
 }
 $('vault-title-input')?.focus();
}

function openVaultFormForEdit(entry) {
 if (!entry || !entry.id) return;
 vaultState.editingId = entry.id;
 if ($('vault-entry-id')) $('vault-entry-id').value = entry.id;
 if ($('vault-form-heading')) $('vault-form-heading').textContent = `Kaydı Düzenle: ${entry.title || 'Şifre'}`;
 if ($('vault-title-input')) $('vault-title-input').value = entry.title || '';
 if ($('vault-category-select')) $('vault-category-select').value = entry.category || 'other';
 if ($('vault-target-input')) $('vault-target-input').value = entry.target_name || entry.doc_file_name || '';
 if ($('vault-username-input')) $('vault-username-input').value = entry.username || '';
 const pwdInput = $('vault-password-input');
 if (pwdInput) {
  pwdInput.value = '';
  pwdInput.type = 'password';
  pwdInput.required = false;
  pwdInput.placeholder = 'Değiştirmek istemiyorsanız boş bırakın';
 }
 if ($('vault-form-pwd-toggle')) $('vault-form-pwd-toggle').textContent = 'Göster';
 if ($('vault-password-hint')) $('vault-password-hint').textContent = '(Boş bırakılırsa mevcut şifre korunur)';
 if ($('vault-url-input')) $('vault-url-input').value = entry.url || '';
 if ($('vault-notes-input')) $('vault-notes-input').value = entry.notes || '';
 if ($('vault-shared-check')) $('vault-shared-check').checked = Boolean(entry.is_shared);
 if ($('vault-save-btn')) $('vault-save-btn').textContent = 'Değişiklikleri Kaydet';
 setInlineFeedback($('vault-form-feedback'), '');
 const card = $('vault-form-card');
 if (card) {
  card.hidden = false;
  card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
 }
 $('vault-title-input')?.focus();
}

function closeVaultForm(silent = false) {
 vaultState.editingId = null;
 const card = $('vault-form-card');
 if (card) card.hidden = true;
 if ($('vault-entry-id')) $('vault-entry-id').value = '';
 const pwdInput = $('vault-password-input');
 if (pwdInput) {
  pwdInput.value = '';
  pwdInput.type = 'password';
 }
 if (!silent) setInlineFeedback($('vault-form-feedback'), '');
}

function generateStrongPassword(length = 16) {
 const upper = 'ABCDEFGHJKLMNPQRSTUVWXYZ';
 const lower = 'abcdefghijkmnopqrstuvwxyz';
 const digits = '23456789';
 const symbols = '!@#$%&*-_+=';
 const all = upper + lower + digits + symbols;
 const rand = max => {
  if (window.crypto && typeof window.crypto.getRandomValues === 'function') {
   const arr = new Uint32Array(1);
   window.crypto.getRandomValues(arr);
   return arr[0] % max;
  }
  return Math.floor(Math.random() * max);
 };
 const chars = [
  upper[rand(upper.length)],
  lower[rand(lower.length)],
  digits[rand(digits.length)],
  symbols[rand(symbols.length)]
 ];
 while (chars.length < length) {
  chars.push(all[rand(all.length)]);
 }
 for (let i = chars.length - 1; i > 0; i--) {
  const j = rand(i + 1);
  [chars[i], chars[j]] = [chars[j], chars[i]];
 }
 return chars.join('');
}

async function fetchVaultSecret(entryId) {
 if (!entryId) return '';
 if (Object.prototype.hasOwnProperty.call(vaultState.revealed, entryId)) {
  return vaultState.revealed[entryId];
 }
 const res = await api(`/api/vault/entries/${encodeURIComponent(entryId)}/secret`);
 const secret = String(res?.password ?? '');
 vaultState.revealed[entryId] = secret;
 return secret;
}

function renderVaultEmpty(host, title, message, ctaLabel = '', onCta = null) {
 const empty = document.createElement('div');
 empty.className = 'mail-empty';
 const icon = document.querySelector('[data-panel="vault"] .mail-hero-icon')?.cloneNode(true);
 if (icon) empty.append(icon);
 const heading = document.createElement('strong');
 heading.textContent = title;
 const text = document.createElement('p');
 text.textContent = message;
 empty.append(heading, text);
 if (ctaLabel && typeof onCta === 'function') {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'button mail-primary';
  button.textContent = ctaLabel;
  button.addEventListener('click', onCta);
  empty.append(button);
 }
 host.append(empty);
}

function renderVaultEntries() {
 const host = $('vault-entries-list');
 if (!host) return;
 host.replaceChildren();
 const entries = Array.isArray(vaultState.entries) ? vaultState.entries : [];
 if (!entries.length) {
  const q = String($('vault-search-input')?.value || '').trim();
  const cat = String($('vault-category-filter')?.value || '').trim();
  if (q || cat) {
   renderVaultEmpty(host, 'Eşleşen şifre kaydı bulunamadı', 'Arama kelimesini veya kategori filtresini temizleyerek tekrar deneyin.');
  } else {
   renderVaultEmpty(
    host,
    'Henüz şifre kaydı yok',
    'Belge şifrelerinizi, portal giriş bilgilerinizi veya ekip içi ortak şifreleri ekleyerek hem güvenle saklayın hem de asistana sorabilin.',
    '+ İlk Şifreyi Ekle',
    openVaultFormForCreate
   );
  }
  return;
 }

 entries.forEach(entry => {
  const card = document.createElement('article');
  card.className = 'vault-entry-card';
  card.dataset.vaultId = entry.id;

  const head = document.createElement('div');
  head.className = 'vault-entry-head';

  const titleWrap = document.createElement('div');
  titleWrap.className = 'vault-entry-title-wrap';
  const titleEl = document.createElement('strong');
  titleEl.textContent = entry.title || 'İsimsiz Kayıt';
  const subEl = document.createElement('span');
  subEl.className = 'admin-row-sub';
  const ownerTxt = entry.is_owner ? 'Sizin kaydınız' : (entry.owner_name ? `Ekleyen: ${entry.owner_name}` : 'Ortak kayıt');
  const updatedTxt = entry.updated_at ? formatShortTime(entry.updated_at) : '';
  subEl.textContent = [ownerTxt, updatedTxt].filter(Boolean).join(' · ');
  titleWrap.append(titleEl, subEl);

  const badges = document.createElement('div');
  badges.className = 'mail-badges-row';
  const catBadge = makeMailBadge(entry.category_label || 'Diğer', entry.category === 'document' ? 'vault-badge-doc' : '');
  const scopeBadge = makeMailBadge(entry.is_shared ? 'Ortak Paylaşım' : 'Kişisel', entry.is_shared ? 'vault-badge-shared' : '');
  badges.append(catBadge, scopeBadge);

  head.append(titleWrap, badges);
  card.append(head);

  const meta = document.createElement('div');
  meta.className = 'vault-entry-meta';
  if (entry.target_name || entry.doc_file_name) {
   const targetWrap = document.createElement('div');
   const tgtLbl = document.createElement('span');
   tgtLbl.className = 'muted small';
   tgtLbl.textContent = 'Hedef / Belge: ';
   const tgtVal = document.createElement('span');
   tgtVal.textContent = entry.target_name || entry.doc_file_name;
   targetWrap.append(tgtLbl, tgtVal);
   if (entry.doc_id) {
    targetWrap.append(document.createTextNode(' '));
    const docBtn = document.createElement('button');
    docBtn.type = 'button';
    docBtn.className = 'text-button';
    docBtn.textContent = 'Belgeyi aç ↗';
    docBtn.addEventListener('click', () => openSource(entry.doc_id));
    targetWrap.append(docBtn);
   }
   meta.append(targetWrap);
  }
  if (entry.username) {
   const userWrap = document.createElement('div');
   const uLbl = document.createElement('span');
   uLbl.className = 'muted small';
   uLbl.textContent = 'Kullanıcı: ';
   const uVal = document.createElement('span');
   uVal.textContent = entry.username;
   userWrap.append(uLbl, uVal);
   meta.append(userWrap);
  }
  if (entry.url) {
   const urlWrap = document.createElement('div');
   const urlLbl = document.createElement('span');
   urlLbl.className = 'muted small';
   urlLbl.textContent = 'Adres: ';
   if (/^https?:\/\//i.test(entry.url)) {
    const a = document.createElement('a');
    a.className = 'text-button';
    a.href = entry.url;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    a.textContent = entry.url;
    urlWrap.append(urlLbl, a);
   } else {
    const uSpan = document.createElement('span');
    uSpan.textContent = entry.url;
    urlWrap.append(urlLbl, uSpan);
   }
   meta.append(urlWrap);
  }
  if (meta.childNodes.length) card.append(meta);

  if (entry.notes) {
   const notesEl = document.createElement('p');
   notesEl.className = 'vault-entry-notes';
   notesEl.textContent = entry.notes;
   card.append(notesEl);
  }

  const secretBar = document.createElement('div');
  secretBar.className = 'vault-secret-bar';

  const isRevealed = Object.prototype.hasOwnProperty.call(vaultState.revealed, entry.id);
  const secretVal = document.createElement('code');
  secretVal.className = isRevealed ? 'vault-secret-value is-revealed' : 'vault-secret-value';
  secretVal.textContent = isRevealed ? vaultState.revealed[entry.id] : (entry.masked_secret || '••••••••');

  const actions = document.createElement('div');
  actions.className = 'vault-entry-actions';

  const revealBtn = document.createElement('button');
  revealBtn.type = 'button';
  revealBtn.className = 'button secondary small-cta';
  revealBtn.textContent = isRevealed ? 'Gizle' : 'Göster';
  revealBtn.addEventListener('click', async () => {
   if (Object.prototype.hasOwnProperty.call(vaultState.revealed, entry.id)) {
    delete vaultState.revealed[entry.id];
    renderVaultEntries();
    return;
   }
   revealBtn.disabled = true;
   revealBtn.textContent = 'Açılıyor…';
   try {
    await fetchVaultSecret(entry.id);
    renderVaultEntries();
   } catch (err) {
    setInlineFeedback($('vault-global-feedback'), err.message || 'Şifre çözülemedi.', 'error');
    revealBtn.disabled = false;
    revealBtn.textContent = 'Göster';
   }
  });
  actions.append(revealBtn);

  const copyBtn = document.createElement('button');
  copyBtn.type = 'button';
  copyBtn.className = 'button secondary small-cta';
  copyBtn.textContent = 'Kopyala';
  copyBtn.addEventListener('click', async () => {
   copyBtn.disabled = true;
   try {
    const secret = await fetchVaultSecret(entry.id);
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
     await navigator.clipboard.writeText(secret);
    } else {
     throw new Error('Tarayıcı pano erişimine izin vermedi.');
    }
    copyBtn.textContent = 'Kopyalandı ✓';
    setTimeout(() => {
     copyBtn.textContent = 'Kopyala';
     copyBtn.disabled = false;
    }, 1800);
   } catch (err) {
    setInlineFeedback($('vault-global-feedback'), err.message || 'Şifre kopyalanamadı.', 'error');
    copyBtn.disabled = false;
    copyBtn.textContent = 'Kopyala';
   }
  });
  actions.append(copyBtn);

  if (entry.can_edit) {
   const editBtn = document.createElement('button');
   editBtn.type = 'button';
   editBtn.className = 'button secondary small-cta';
   editBtn.textContent = 'Düzenle';
   editBtn.addEventListener('click', () => openVaultFormForEdit(entry));
   actions.append(editBtn);
  }

  if (entry.can_delete) {
   const delBtn = document.createElement('button');
   delBtn.type = 'button';
   delBtn.className = 'button secondary danger-ghost small-cta';
   delBtn.textContent = 'Sil';
   delBtn.addEventListener('click', async () => {
    if (!window.confirm(`"${entry.title || 'Bu kayıt'}" şifre kaydı kalıcı olarak silinsin mi?`)) return;
    delBtn.disabled = true;
    try {
     await api(`/api/vault/entries/${encodeURIComponent(entry.id)}`, undefined, 'DELETE');
     delete vaultState.revealed[entry.id];
     if (vaultState.editingId === entry.id) closeVaultForm(true);
     setInlineFeedback($('vault-global-feedback'), 'Şifre kaydı silindi.', 'ok');
     await refreshVaultEntries();
    } catch (err) {
     setInlineFeedback($('vault-global-feedback'), err.message || 'Şifre kaydı silinemedi.', 'error');
     delBtn.disabled = false;
    }
   });
   actions.append(delBtn);
  }

  secretBar.append(secretVal, actions);
  card.append(secretBar);
  host.append(card);
 });
}

async function refreshVaultEntries(signal) {
 if (!canAccessArchive()) return;
 const q = String($('vault-search-input')?.value || '').trim();
 const category = String($('vault-category-filter')?.value || '').trim();
 const params = new URLSearchParams();
 if (q) params.set('q', q);
 if (category) params.set('category', category);
 const suffix = params.toString() ? `?${params.toString()}` : '';
 try {
  const data = await api(`/api/vault/entries${suffix}`, undefined, 'GET', { signal });
  vaultState.entries = Array.isArray(data?.entries) ? data.entries : [];
  vaultState.stats = data?.stats || { total: vaultState.entries.length, document_count: 0, shared_count: 0, private_count: 0 };
  vaultState.categories = Array.isArray(data?.categories) ? data.categories : [];
  vaultState.docChoices = Array.isArray(data?.doc_choices) ? data.doc_choices : [];
  updateVaultKpis();
  populateVaultDocChoices(vaultState.docChoices);
  renderVaultEntries();
 } catch (err) {
  if (err?.name === 'AbortError') return;
  setInlineFeedback($('vault-global-feedback'), err.message || 'Şifre kasası yüklenemedi.', 'error');
 }
}

$('vault-refresh-btn')?.addEventListener('click', () => {
 setInlineFeedback($('vault-global-feedback'), '');
 refreshVaultEntries();
});
$('vault-new-toggle-btn')?.addEventListener('click', () => {
 const card = $('vault-form-card');
 if (card && !card.hidden && !vaultState.editingId) closeVaultForm();
 else openVaultFormForCreate();
});
$('vault-cancel-btn')?.addEventListener('click', () => closeVaultForm());

$('vault-form-pwd-toggle')?.addEventListener('click', () => {
 const inp = $('vault-password-input');
 const btn = $('vault-form-pwd-toggle');
 if (!inp || !btn) return;
 if (inp.type === 'password') {
  inp.type = 'text';
  btn.textContent = 'Gizle';
 } else {
  inp.type = 'password';
  btn.textContent = 'Göster';
 }
});

$('vault-form-pwd-gen')?.addEventListener('click', () => {
 const inp = $('vault-password-input');
 const btn = $('vault-form-pwd-toggle');
 if (!inp) return;
 inp.value = generateStrongPassword(16);
 inp.type = 'text';
 if (btn) btn.textContent = 'Gizle';
 inp.focus();
});

$('vault-search-input')?.addEventListener('input', () => {
 if (vaultState.searchTimer) clearTimeout(vaultState.searchTimer);
 vaultState.searchTimer = setTimeout(() => {
  refreshVaultEntries();
 }, 220);
});

$('vault-category-filter')?.addEventListener('change', () => {
 refreshVaultEntries();
});

$('vault-entry-form')?.addEventListener('submit', async event => {
 event.preventDefault();
 setInlineFeedback($('vault-form-feedback'), '');
 const editId = vaultState.editingId || String($('vault-entry-id')?.value || '').trim();
 const title = String($('vault-title-input')?.value || '').trim();
 const category = String($('vault-category-select')?.value || 'other').trim();
 const target_name = String($('vault-target-input')?.value || '').trim();
 const username = String($('vault-username-input')?.value || '').trim();
 const password = String($('vault-password-input')?.value || '');
 const url = String($('vault-url-input')?.value || '').trim();
 const notes = String($('vault-notes-input')?.value || '').trim();
 const is_shared = Boolean($('vault-shared-check')?.checked);

 if (!title) {
  setInlineFeedback($('vault-form-feedback'), 'Kayıt başlığı zorunludur.', 'error');
  return;
 }
 if (!editId && !password) {
  setInlineFeedback($('vault-form-feedback'), 'Yeni kayıt için şifre alanı boş bırakılamaz.', 'error');
  return;
 }

 const matchedChoice = (vaultState.docChoices || []).find(
  c => String(c?.file_name || '').trim().toLocaleLowerCase('tr-TR') === target_name.toLocaleLowerCase('tr-TR')
 );
 const doc_id = matchedChoice && matchedChoice.id ? Number(matchedChoice.id) : null;

 const saveBtn = $('vault-save-btn');
 if (saveBtn) {
  saveBtn.disabled = true;
  saveBtn.textContent = 'Kaydediliyor…';
 }

 try {
  if (editId) {
   const payload = {
    title,
    category,
    target_name,
    doc_id,
    username,
    url,
    notes,
    is_shared
   };
   if (password) payload.password = password;
   await api(`/api/vault/entries/${encodeURIComponent(editId)}`, payload, 'PUT');
   delete vaultState.revealed[editId];
   setInlineFeedback($('vault-global-feedback'), 'Şifre kaydı güncellendi.', 'ok');
  } else {
   await api('/api/vault/entries', {
    title,
    category,
    target_name,
    doc_id,
    username,
    password,
    url,
    notes,
    is_shared
   }, 'POST');
   setInlineFeedback($('vault-global-feedback'), 'Yeni şifre kaydı şifrelenerek kasaya eklendi.', 'ok');
  }
  closeVaultForm(true);
  await refreshVaultEntries();
 } catch (err) {
  setInlineFeedback($('vault-form-feedback'), err.message || 'Şifre kaydedilemedi.', 'error');
 } finally {
  if (saveBtn) {
   saveBtn.disabled = false;
   saveBtn.textContent = vaultState.editingId ? 'Değişiklikleri Kaydet' : 'Şifreyi Kaydet';
  }
 }
});
