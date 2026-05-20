/* Blue Wallet — frontend controller */
// Backend URL: set in config.js (which loads first). Empty string = same origin,
// which is what `python backend/app.py` uses locally.
const API = (typeof window !== 'undefined' && window.BLUE_WALLET_BACKEND) || '';
let CHART = {};

/* ---------- scroll reveal (Wispr-style) ---------- */
const io = new IntersectionObserver(es => {
  es.forEach(e => { if (e.isIntersecting) { e.target.classList.add('in'); io.unobserve(e.target); } });
}, { threshold: .12 });
function bindReveals(){ document.querySelectorAll('.reveal:not(.in)').forEach(el => io.observe(el)); }
bindReveals();

addEventListener('scroll', () => {
  document.getElementById('nav').classList.toggle('scrolled', scrollY > 30);
});

function toast(msg, err) {
  const t = document.getElementById('toast');
  t.textContent = msg; t.className = 'toast show' + (err ? ' err' : '');
  setTimeout(() => t.className = 'toast', 3400);
}
function reveal(id){ const s=document.getElementById(id); s.classList.remove('hidden'); bindReveals();
  setTimeout(()=>s.querySelectorAll('.reveal').forEach(r=>r.classList.add('in')),50); }

/* ---------- file upload ---------- */
const drop = document.getElementById('drop');
const input = document.getElementById('fileInput');
let chosen = [];

drop.onclick = () => input.click();
['dragover','dragenter'].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add('over'); }));
['dragleave','drop'].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove('over'); }));
drop.addEventListener('drop', e => addFiles(e.dataTransfer.files));
input.onchange = () => addFiles(input.files);

function guessRole(name){
  const n = name.toLowerCase();
  if (n.includes('pay')) return 'payments';
  if (n.includes('cust')) return 'customers';
  if (n.includes('merch')) return 'merchants';
  if (n.includes('ops') || n.includes('review') || n.includes('note')) return 'ops notes';
  return 'auto-detect';
}
function addFiles(list){
  for (const f of list) if (f.name.endsWith('.csv') && !chosen.find(c=>c.name===f.name)) chosen.push(f);
  renderFiles();
}
function renderFiles(){
  const el = document.getElementById('fileList');
  el.innerHTML = chosen.map((f,i)=>`<div class="file-row">
    <span>📄 ${f.name} <span style="color:var(--muted)">· ${(f.size/1024).toFixed(0)} KB</span></span>
    <span><span class="tag">${guessRole(f.name)}</span>
    <span style="cursor:pointer;color:var(--muted);margin-left:10px" onclick="rmFile(${i})">✕</span></span></div>`).join('');
  document.getElementById('cleanBtn').disabled = chosen.length === 0;
}
window.rmFile = i => { chosen.splice(i,1); renderFiles(); };

/* ---------- use sample data ---------- */
document.getElementById('useSample').onclick = async () => {
  toast('Loading sample dataset…');
  try {
    const names = ['payments.csv','customers.csv','merchants.csv','ops_review_notes.csv'];
    chosen = [];
    for (const n of names){
      const r = await fetch('sample_data/'+n);
      if (!r.ok) throw 0;
      chosen.push(new File([await r.blob()], n, {type:'text/csv'}));
    }
    renderFiles(); toast('Sample dataset loaded — click Clean & validate');
  } catch { toast('Sample data not found. Place CSVs in frontend/sample_data/', true); }
};

/* ---------- clean ---------- */
document.getElementById('cleanBtn').onclick = async () => {
  const btn = document.getElementById('cleanBtn');
  btn.innerHTML = '<span class="spinner"></span> Cleaning…'; btn.disabled = true;
  const fd = new FormData();
  chosen.forEach((f,i)=>fd.append('f'+i, f));
  try {
    const r = await fetch(API+'/api/upload', { method:'POST', body:fd });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error);
    renderClean(d);
    toast('Data cleaned — '+d.detected.payments+' payments ready');
    await loadAnalysis();
    reveal('analysisSection'); reveal('model');
  } catch(e){ toast(e.message || 'Upload failed', true); }
  btn.innerHTML = 'Clean & validate'; btn.disabled = false;
};

function renderClean(d){
  document.getElementById('cleanEmpty').classList.add('hidden');
  document.getElementById('cleanContent').classList.remove('hidden');
  document.getElementById('cleanLog').innerHTML = d.clean_log.length
    ? d.clean_log.map(l=>`<div class="logitem"><span>${l.step}</span><b>${l.detail}</b></div>`).join('')
    : '<div class="logitem"><span>No issues found</span><b>clean</b></div>';
  const q = d.quality;
  const items = [
    ['Resolved labels', q.labelled, 'var(--good)'],
    ['Unresolved / unlabelled', q.unlabelled, 'var(--warn)'],
    ['Missing customer ID', q.missing_customer, 'var(--muted)'],
    ['Missing merchant ID', q.missing_merchant, 'var(--muted)'],
    ['Unknown currency', q.unknown_currency, 'var(--muted)'],
    ['Bad timestamps', q.unparsed_timestamps, 'var(--muted)'],
  ];
  document.getElementById('qualityGrid').innerHTML = items.map(([l,v,c])=>
    `<div style="padding:13px 16px;background:rgba(255,255,255,.03);border-radius:10px">
      <div style="font-family:Bricolage Grotesque;font-size:22px;font-weight:800;color:${c}">${v}</div>
      <div style="font-size:12px;color:var(--muted)">${l}</div></div>`).join('');
}

/* ---------- analysis ---------- */
async function loadAnalysis(){
  const r = await fetch(API+'/api/analyze'); const d = await r.json();
  if (!r.ok) return;
  const s = d.summary;
  document.getElementById('statGrid').innerHTML = [
    ['£'+s.total_value.toLocaleString(), 'Total payment value'],
    [s.total_payments, 'Payments analysed'],
    [s.fraud_rate+'%', 'Confirmed fraud rate'],
    ['£'+s.median_amount, 'Median payment'],
  ].map(([v,l])=>`<div class="stat"><div class="v grad-text">${v}</div><div class="l">${l}</div></div>`).join('');

  const opts = (max)=>({responsive:true,plugins:{legend:{display:false}},
    scales:{y:{grid:{color:'rgba(255,255,255,.05)'},ticks:{color:'#9AA3CF'},max:max},
            x:{grid:{display:false},ticks:{color:'#9AA3CF',font:{size:10}}}}});
  const grad = (ctx)=>{ const g=ctx.createLinearGradient(0,0,0,240);
    g.addColorStop(0,'#45D0E6'); g.addColorStop(1,'#9B45F5'); return g; };

  mkBar('chChannel', d.by_channel.map(x=>x.label), d.by_channel.map(x=>x.fraud_rate), grad, opts());
  mkBar('chCategory', d.by_category.map(x=>x.label), d.by_category.map(x=>x.fraud_rate), grad, opts());
  mkBar('chAmount', d.amount_buckets.map(x=>x.label), d.amount_buckets.map(x=>x.fraud_rate), grad, opts());
  mkLine('chHour', [...Array(24).keys()].map(h=>h+':00'), d.hourly_fraud);
}
function mkBar(id, labels, data, gradFn, opts){
  if (CHART[id]) CHART[id].destroy();
  const c = document.getElementById(id).getContext('2d');
  CHART[id] = new Chart(c, { type:'bar', data:{labels,datasets:[{data,
    backgroundColor:gradFn(c),borderRadius:6,maxBarThickness:34}]}, options:opts });
}
function mkLine(id, labels, data){
  if (CHART[id]) CHART[id].destroy();
  const c = document.getElementById(id).getContext('2d');
  const g = c.createLinearGradient(0,0,0,240);
  g.addColorStop(0,'rgba(69,208,230,.4)'); g.addColorStop(1,'rgba(69,208,230,0)');
  CHART[id] = new Chart(c, { type:'line', data:{labels,datasets:[{data,
    borderColor:'#45D0E6',backgroundColor:g,fill:true,tension:.4,pointRadius:0,borderWidth:2}]},
    options:{responsive:true,plugins:{legend:{display:false}},
    scales:{y:{grid:{color:'rgba(255,255,255,.05)'},ticks:{color:'#9AA3CF'}},
            x:{grid:{display:false},ticks:{color:'#9AA3CF',font:{size:9},maxTicksLimit:12}}}} });
}

/* ---------- train ---------- */
document.getElementById('trainBtn').onclick = async () => {
  const b = document.getElementById('trainBtn');
  b.innerHTML = '<span class="spinner"></span> Training…'; b.disabled = true;
  try {
    const r = await fetch(API+'/api/train', { method:'POST' });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error);
    renderModel(d);
    toast('Random Forest trained');
    await loadQueue(); reveal('triage'); reveal('simSection'); initSim();
  } catch(e){ toast(e.message || 'Training failed', true); }
  b.innerHTML = 'Retrain Random Forest'; b.disabled = false;
};

function renderModel(d){
  document.getElementById('modelEmpty').classList.add('hidden');
  document.getElementById('modelContent').classList.remove('hidden');
  const m = d.metrics;
  document.getElementById('metricGrid').innerHTML = [
    [(m.recall*100).toFixed(0)+'%','Recall (fraud caught)'],
    [(m.precision*100).toFixed(0)+'%','Precision'],
    [m.roc_auc ?? '—','ROC-AUC'],
    [m.labelled_rows,'Training rows (resolved)'],
  ].map(([v,l])=>`<div class="metric"><div class="mv grad-text">${v}</div><div class="ml">${l}</div></div>`).join('');

  const max = Math.max(...d.feature_importance.map(f=>f.importance));
  document.getElementById('impList').innerHTML = d.feature_importance.map((f,i)=>
    `<div class="imp-bar"><div class="top"><span>${f.feature}</span>
      <span style="color:var(--muted)">${(f.importance*100).toFixed(1)}%</span></div>
      <div class="imp-track"><div class="imp-fill" data-w="${(f.importance/max*100)}"></div></div></div>`).join('');
  setTimeout(()=>document.querySelectorAll('.imp-fill').forEach(e=>e.style.width=e.dataset.w+'%'),100);

  const cm = d.confusion_matrix;
  const cell=(v,c)=>`<div style="padding:18px;text-align:center;background:${c};border-radius:10px">
    <div style="font-family:Bricolage Grotesque;font-size:26px;font-weight:800">${v}</div></div>`;
  document.getElementById('cmBox').innerHTML =
    `<div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
      ${cell(cm[0][0],'rgba(62,217,164,.14)')}${cell(cm[0][1],'rgba(255,194,75,.14)')}
      ${cell(cm[1][0],'rgba(255,107,122,.14)')}${cell(cm[1][1],'rgba(62,217,164,.14)')}</div>`;
  document.getElementById('cmNote').textContent =
    `True legit · False alarm (top) / Missed fraud · Caught fraud (bottom). ${m.fraud_rows} fraud cases in training.`;
}

/* ---------- triage queue ---------- */
async function loadQueue(){
  const r = await fetch(API+'/api/score'); const d = await r.json();
  if (!r.ok) return;
  document.getElementById('bandGrid').innerHTML = [
    ['High', d.bands.High, 'var(--bad)'],['Medium', d.bands.Medium, 'var(--warn)'],['Low', d.bands.Low, 'var(--good)']
  ].map(([l,v,c])=>`<div class="stat"><div class="v" style="color:${c}">${v}</div>
    <div class="l">${l}-risk payments</div></div>`).join('');
  document.getElementById('queueBody').innerHTML = d.queue.map(q=>`<div class="q-row">
    <div><b>${q.payment_id}</b><br><span style="color:var(--muted);font-size:12px">${q.customer_id} · £${q.amount.toLocaleString()} · ${q.channel}</span></div>
    <div style="font-family:Bricolage Grotesque;font-weight:800;font-size:17px">${q.score}%</div>
    <div><span class="band ${q.band}">${q.band}</span></div>
    <div class="reasons hide-m">${q.reasons.map(x=>`<span>${x}</span>`).join('')}</div>
    <div class="hide-m" style="font-size:12px;color:var(--muted)">${q.current_status||'—'}</div></div>`).join('');
}

/* ---------- simulator ---------- */
function initSim(){
  const ids=['Amount','Hour','Vel','Age'];
  ids.forEach(i=>document.getElementById('s'+i).oninput=updateSim);
  ['cMismatch','cWatch','cCharge'].forEach(i=>document.getElementById(i).onclick=function(){this.classList.toggle('on');updateSim();});
  updateSim();
}
let simT;
function updateSim(){
  const a=+sAmount.value,h=+sHour.value,v=+sVel.value,g=+sAge.value;
  vAmount.textContent='£'+a.toLocaleString();
  vHour.textContent=String(h).padStart(2,'0')+':00';
  vVel.textContent=v; vAge.textContent=g;
  clearTimeout(simT);
  simT=setTimeout(async()=>{
    const body={amount:a,hour:h,velocity_1h:v,account_age:g,
      country_mismatch:cMismatch.classList.contains('on'),
      watchlist:cWatch.classList.contains('on'),
      chargebacks:cCharge.classList.contains('on')?4:0,
      channel_risk:2,merchant_risk:cWatch.classList.contains('on')?2:1};
    try{
      const r=await fetch(API+'/api/simulate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
      const d=await r.json(); if(!r.ok) return;
      drawGauge(d.score);
      gPct.textContent=d.score+'%';
      const col=d.band==='High'?'var(--bad)':d.band==='Medium'?'var(--warn)':'var(--good)';
      const bg=d.band==='High'?'rgba(255,107,122,.16)':d.band==='Medium'?'rgba(255,194,75,.16)':'rgba(62,217,164,.16)';
      const gd=document.getElementById('gDecision');
      gd.textContent=d.decision; gd.style.background=bg; gd.style.color=col;
      gReasons.innerHTML=d.reasons.map(x=>`<span>${x}</span>`).join('');
    }catch{}
  },180);
}
function drawGauge(pct){
  const c=document.getElementById('gaugeC').getContext('2d');
  c.clearRect(0,0,200,200);
  c.lineWidth=14; c.lineCap='round';
  c.beginPath(); c.arc(100,100,80,.75*Math.PI,2.25*Math.PI); c.strokeStyle='rgba(255,255,255,.07)'; c.stroke();
  const grd=c.createLinearGradient(0,0,200,200);
  grd.addColorStop(0,'#45D0E6'); grd.addColorStop(.5,'#3B7FF5'); grd.addColorStop(1,'#9B45F5');
  c.beginPath(); c.arc(100,100,80,.75*Math.PI,(.75+1.5*pct/100)*Math.PI); c.strokeStyle=grd; c.stroke();
}

/* ---------- chatbot ---------- */
const fab=document.getElementById('chatFab'), win=document.getElementById('chatWin');
function toggleChat(){ win.classList.toggle('open'); }
fab.onclick=toggleChat;
async function sendChat(){
  const i=document.getElementById('chatInput'), txt=i.value.trim();
  if(!txt) return;
  const body=document.getElementById('chatBody');
  body.insertAdjacentHTML('beforeend',`<div class="msg me">${esc(txt)}</div>`);
  i.value=''; body.scrollTop=body.scrollHeight;
  const t=document.createElement('div'); t.className='msg bot typing';
  t.innerHTML='<span></span><span></span><span></span>'; body.appendChild(t); body.scrollTop=body.scrollHeight;
  try{
    const r=await fetch(API+'/api/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({message:txt})});
    const d=await r.json(); t.remove();
    body.insertAdjacentHTML('beforeend',`<div class="msg bot">${esc(d.reply||d.error||'No response')}</div>`);
  }catch{ t.remove(); body.insertAdjacentHTML('beforeend',`<div class="msg bot">Connection error — is the server running?</div>`); }
  body.scrollTop=body.scrollHeight;
}
function esc(s){ return s.replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])); }
document.getElementById('chatSend').onclick=sendChat;
document.getElementById('chatInput').addEventListener('keydown',e=>{ if(e.key==='Enter') sendChat(); });
