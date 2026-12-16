// Admin-only monitoring. Render model/user text literally and preserve the open detail while polling.
(()=>{
 const el=id=>document.getElementById(id), get=id=>el('dc-'+id);
 const panel=el('admin-panel-development'), dialog=el('admin-dialog');
 const url='/api/admin/development';
 const labels={cooldown:'5 saatlik ara',queued:'Sırada',approved:'Onaylandı',pending:'Tekrar denenecek',working:'Kod yazılıyor',
  reviewing:'Şef inceliyor',diagnosing:'Teşhis',testing:'Test ediliyor',planned:'Plan hazır',planning:'İnceleniyor',
  blocked:'Engellendi',failed:'Başarısız',no_incidents:'Sorun bulunmadı',empty:'Rapor yok',complete:'Tamamlandı',
  paused:'Duraklatıldı',stopped:'Durduruldu',idle:'Bekliyor',preparing:'Kayıtlar hazırlanıyor',bulk:'Toplu analiz',inventory:'Kayıtlar inceleniyor',repairs:'Düzeltmeler sürüyor'};
 const date=(s,options={hour:'2-digit',minute:'2-digit',second:'2-digit'})=>s?new Date(s).toLocaleString('tr-TR',{timeZone:'Europe/Istanbul',...options}):'—';
 const txt=(id,v)=>{get(id).textContent=v;};
 const node=(tag,value,cls)=>{const n=document.createElement(tag);if(value!=null)n.textContent=value;if(cls)n.className=cls;return n;};
 let timer, generation=0, sequence=0, selection='', signature='', current, busy=false, aborter;
 const live=()=>dialog.open&&!panel.hidden&&!document.hidden;
 function message(s){txt('alert',s);get('alert').hidden=!s;}
 function section(parent,title,value){
  if(!value)return;
  parent.append(node('h5',title),node('p',value));
 }
 function testResults(parent,tests){
  if(!tests||!Object.keys(tests).length)return;
  parent.append(node('h5',tests.ok?'Testler geçti':'Doğrulama başarısız'));
  if(tests.reason)parent.append(node('p',tests.reason));
  for(const [k,label] of [['before','Önce'],['after','Sonra'],['suite','Temel testler']]){
   if(!tests[k])continue;
   const rows=Object.entries(tests[k]), passed=rows.filter(([,v])=>v==='passed').length;
   const d=node('details');d.append(node('summary',label+' · '+passed+'/'+rows.length+' geçti'));
   for(const [name,result] of rows)d.append(node('p',result+' · '+name));
   parent.append(d);
  }
 }
 async function attempt(job,n,container){
  const token=++sequence;
  container.replaceChildren(node('p','Deneme yükleniyor…'));
  try{
   const result=await api(url+'/'+encodeURIComponent(job.id)+'/'+n);
   if(token!==sequence||!container.isConnected)return;
   container.replaceChildren();
   section(container,'İşçi raporu',result.worker);
   testResults(container,result.tests);
   if(result.review)section(container,result.review.approved?'Şef onayı':'Şefin geri bildirimi',result.review.explanation);
   if(result.patch){
    const block=node('details');block.append(node('summary','Kod değişiklikleri'+(result.truncated?' · kısaltıldı':'')));
    const pre=node('pre');
    for(const line of result.patch.split('\n')){
     const c=line.startsWith('+')?'added':line.startsWith('-')?'removed':line.startsWith('@@')?'hunk':'';
     pre.append(node('span',line+'\n',c));
    }
    block.append(pre);container.append(block);
   }
   if(!container.childNodes.length)container.append(node('p','Bu denemede henüz rapor yok.'));
  }catch(e){if(token===sequence)container.replaceChildren(node('p',e.message));}
 }
 const releaseLabels={waiting:'Yayın bekliyor',publishing:'Yayımlanıyor',live:'Yayında',failed:'Yayın durdu'};
 function detail(job){
  const area=get('detail'),key=JSON.stringify([get('day').value,job]);
  if(signature===key)return;
  signature=key;sequence++;area.replaceChildren();area.scrollTop=0;
  if(!job){area.append(node('h4','Sorun ayrıntıları'),node('p','Gösterilecek sorun yok.'));return;}
  const row=node('div',null,'dc-line');
  const groups=job.inputs||[job.input];
  row.append(node('small','Sorun '+(current.issues.indexOf(job)+1)+' · '+groups.length+' grup'),node('b',labels[job.state]||job.state));
  area.append(row,node('h4',job.title));
  area.append(node('p','Kaynak grupları · '+groups.map(i=>i+1).join(', ')));
  if(job.release_status){
   area.append(node('p',(releaseLabels[job.release_status]||job.release_status)+(job.release_sha?' · '+job.release_sha.slice(0,8):'')));
   if(job.release_error)area.append(node('p',job.release_error,'dc-warning'));
  }
  if(job.previous)area.append(node('p','Tekrarlanan sorun · '+job.previous,'dc-warning'));
  if(job.tests_passed===false)area.append(node('p','Bağımsız testler geçmedi. Yama kabul edilmedi.','dc-warning'));
  section(area,'Teşhis',job.diagnosis);
  section(area,'Çözüm planı',job.plan);
  section(area,'Kabul ölçütleri',job.criteria);
  if(job.attempts){
   const select=node('select');select.setAttribute('aria-label','Deneme seçimi');
   for(let n=job.attempts;n>0;n--)select.add(new Option('Deneme '+n,n));
   const container=node('div');
   select.addEventListener('change',()=>attempt(job,select.value,container));
   area.append(select,container);attempt(job,job.attempts,container);
  }else if(!job.plan)area.append(node('p','Şef henüz çözüm planı hazırlamadı.'));
 }
 function jobPriority(j){
  return j.priority?' · '+['','Kritik','Yüksek','Orta','Düşük'][j.priority]+' · '+j.inputs.length+' grup':'';
 }
 function queue(){
  if(!current)return;
  const jobs=current.issues,filter=get('filter').value;
  const rows=jobs.filter(j=>!filter||j.state===filter);
  const active=rows.find(x=>x.id===selection)||rows.find(x=>x.id===current.active)||rows[0];
  txt('queue-title','Sorun sırası · '+rows.length);
  const list=get('list');
  const key=JSON.stringify(rows.map(j=>[j.id,j.title,j.state,j.release_status,j.priority,j.inputs]));
  if(list.dataset.key!==key){
   list.dataset.key=key;
   const scroll=list.scrollTop;
   list.replaceChildren();
   for(const j of rows){
    const b=node('button');b.type='button';b.dataset.job=j.id;
    const rank=jobPriority(j);
    b.append(node('small',String(jobs.indexOf(j)+1).padStart(2,'0')+'  ·  '+(releaseLabels[j.release_status]||labels[j.state]||j.state)+rank),node('span',j.title));
    b.title=j.title;b.addEventListener('click',()=>{selection=j.id;queue();});
    list.append(b);
   }
   if(!rows.length)list.append(node('p','Gösterilecek kayıt yok.'));
   list.scrollTop=scroll;
  }
  for(const b of list.querySelectorAll('button'))b.setAttribute('aria-pressed',String(b.dataset.job===active?.id));
  detail(active);
 }
 function render(data){
  current=data;
  const history=!!get('day').value, running=!!data.running?.length;
  const paused=data.control==='pause', stopped=data.control==='stop';
  const job=data.issues.find(j=>j.id===data.active);
  const total=data.total, done=data.scanned;
  const ratio=total&&done!=null?Math.min(100,100*done/total):0;
  const historicalStatus=labels[data.status]||data.status;
  const state=history?historicalStatus:running?(paused?'Duraklatılıyor':stopped?'Durduruluyor':labels[job?.state]||labels[data.phase]||'Çalışıyor'):
   paused?labels.paused:stopped?labels.stopped:data.status==='planning'?labels.idle:historicalStatus;
  const selected=get('day').value;
  if(get('day').dataset.key!==data.history.join(',')){
   get('day').dataset.key=data.history.join(',');
   get('day').replaceChildren(new Option('Canlı görünüm',''));
   for(const d of data.history)get('day').add(new Option(d.split('-').reverse().join('.')+' · Rapor',d));
   get('day').value=selected;
  }
  txt('badge',state);get('badge').classList.toggle('active',running);
  txt('clock',history?'Rapor · '+selected:'Son kontrol '+date(new Date())+' · 5 sn');
  txt('count',total!=null&&done!=null?done+' / '+total:'—');
  get('progress').value=ratio;
  txt('percent',total?'%'+ratio.toLocaleString('tr-TR',{maximumFractionDigits:1}):'');
  txt('totals',data.issues.length+' bulgu · '+data.issues.filter(j=>j.state==='approved').length+' onay');
  txt('chief',(data.chief||'CLI varsayılanı')+(data.fallback?' · yedek':''));
  txt('worker',data.worker);
  const index=job?data.issues.indexOf(job)+1:null;
  txt('chief-work',history?'Rapor kaydı':!running?'Bekliyor':job?(['reviewing','diagnosing'].includes(job.state)?labels[job.state]+' · Sorun '+index:'İşçi sonucunu bekliyor'):
   data.phase==='bulk'?'Gruplar birlikte inceleniyor ve tekrarlar birleştiriliyor':data.phase==='preparing'?'Kanıtlar hazırlanıyor':
   data.phase==='inventory'&&total>done?'Grup '+(done+1)+' inceleniyor':'Sıradaki sorun hazırlanıyor');
  txt('worker-work',running&&job&&['working','testing'].includes(job.state)?labels[job.state]+' · Sorun '+index:'Bekliyor');
  get('usage').hidden=history;
  txt('quota-time',(data.quota.error?'Son geçerli ölçüm · ':'')+(data.quota.checked?date(data.quota.checked):'—'));
  for(const [id,title] of [['hours','5 saatlik'],['week','Haftalık']]){
   const info=data.quota[id];
   txt(id,title+' · '+(info?'%'+info.left:'Veri yok'));
   get(id).title=info?.reset?'Yenilenme '+date(info.reset,{day:'numeric',month:'long',hour:'2-digit',minute:'2-digit'}):'';
  }
  get('actions').hidden=history;
  const disabled=busy||data.running===null||history;
  const waiting=data.next_run&&Date.parse(data.next_run)>Date.now();
  const next=waiting?data.next_run:data.scan_after;
  const resumeAt=next?date(next,{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit',second:'2-digit'}):'';
  const why={approved:'İki onay tamamlandı',attempts:'Deneme sınırına ulaşıldı',error:'Çalışma kesildi'};
  get('start').disabled=!!(disabled||running||data.mode==='off'||(waiting&&!paused));
  txt('start',paused?'Devam et':'Başlat');
  get('pause').disabled=disabled||(!running&&!waiting)||paused||stopped;
  get('stop').disabled=disabled||(!running&&!paused)||stopped;
  txt('control-note',history?'Çalışma gününe ait son rapor':data.running===null?'Görev denetimi kullanılamıyor.':
   data.mode==='off'?'Otomatik geliştirme kapalı.':paused?'Devam edene kadar otomatik çalışma bekler.':
   data.running.includes('legacy')?'Gündüz görevi · Kesinti halinde son kayıtlı gruptan devam edilir.':
   data.mode==='auto'?('Bu tur '+data.round_approved+'/2 onay · '+(waiting?
    (why[data.wait_reason]||'Bekleniyor')+' · Devam '+resumeAt:next?'Yeni kayıt taraması '+resumeAt:'İki onaydan sonra 5 saat ara')):
   'Plan başlangıcı '+String(data.hour).padStart(2,'0')+'.00 · '+(data.updated?'Son kayıt '+date(data.updated):'İstanbul saati'));
  const warnings=data.limitations||[];
  get('limitations').hidden=!warnings.length;
  txt('limits',warnings.join('\n\n'));
  message(data.run_error?'Çalışma kesildi · '+(data.reason||data.run_error):!history&&data.quota.error==='login_required'?'Kota okunamadı. Yakup üzerinde Antigravity oturumunu kontrol edin.':'');
  queue();
 }
 async function refresh(){
  clearTimeout(timer);
  if(!live())return;
  const id=++generation;
  aborter?.abort();aborter=new AbortController();
  const day=get('day').value;
  try{
   const data=await api(url+(day?'?day='+encodeURIComponent(day):''),undefined,'GET',{signal:aborter.signal});
   if(id===generation&&live())render(data);
  }catch(e){
   if(id===generation){message('Veri yenilenemedi. '+e.message);for(const b of get('actions').querySelectorAll('button'))b.disabled=true;}
  }finally{if(id===generation&&live()&&!day)timer=setTimeout(refresh,5000);}
 }
 function visibility(){
  if(live()){refresh();return;}
  clearTimeout(timer);generation++;aborter?.abort();sequence++;signature='';
 }
 async function command(action){
  if(busy||!live()||get('day').value)return;
  if(action==='stop'&&!confirm('Bu çalışmayı durdurmak istiyor musunuz? Kayıtlı ilerleme korunur. Otomatik çalışma yarına kadar bekler.'))return;
  if(action==='pause'&&current.running?.includes('legacy')&&!confirm('Son kaydedilmemiş adım tekrarlanabilir. Duraklatılsın mı?'))return;
  busy=true;for(const b of get('actions').querySelectorAll('button'))b.disabled=true;
  try{await api(url,{action});await new Promise(resolve=>setTimeout(resolve,850));}
  catch(e){message(e.message);busy=false;return;}
  busy=false;refresh();
 }
 get('start').onclick=()=>command(current?.control==='pause'?'resume':'start');
 get('pause').onclick=()=>command('pause');
 get('stop').onclick=()=>command('stop');
 get('filter').onchange=()=>{selection='';queue();};
 get('day').onchange=()=>{selection='';refresh();};
 get('settings').onclick=()=>{el('admin-tab-feedback-btn').click();el('nightly-panel').open=true;el('nightly-panel').scrollIntoView({block:'start'});};
 new MutationObserver(visibility).observe(panel,{attributes:true,attributeFilter:['hidden']});
 new MutationObserver(visibility).observe(dialog,{attributes:true,attributeFilter:['open']});
 document.addEventListener('visibilitychange',visibility);
})();
