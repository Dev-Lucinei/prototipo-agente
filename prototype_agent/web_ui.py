"""Interface web embutida do Kodama — fidelidade ao design do Stitch.

Layout desktop em 3 colunas como projetado no Google Stitch
(projeto "Kodama AI Assistant Interface"): sidebar de sessões com
busca e agrupamento Hoje/Ontem/Anteriores, chat central com card de
aprovação detalhado e painel direito Memória & Ferramentas. Design
system Kodama Forest: primária #144227, superfície #FBF9F4, escuro
carvão-floresta #131411, cantos 16-24px. Página única, CSS/JS
embutidos, zero CDN (offline/local), stdlib apenas. Todos os dados
vêm da API real (/api/status, /api/sessions, /api/memory, /api/tools,
/api/approvals, /api/chat); nenhuma telemetria é inventada e a
permissão exibida é a efetiva do modo global, sem fingir controle
individual por ferramenta.
"""

UI = """<!doctype html>
<html lang="pt-BR" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kodama — Protótipo de Agente</title>
<style>
:root{
  --primary:#144227; --primary-soft:#1d5c38; --sage:#8fae94; --moss:#5b7a5e;
  --earth:#b08968; --bg:#f3efe4; --surface:#FBF9F4; --surface-2:#f0ead9;
  --card:#ffffff; --text:#1c2a1e; --muted:#66755f; --border:#ddd5bf;
  --user-bg:#144227; --user-text:#fbf9f4; --danger:#9c3d2e; --warn:#8a6d1f;
  --shadow:0 10px 30px rgba(20,66,39,.12); --radius:20px;
}
html[data-theme="dark"]{
  --bg:#131411; --surface:#1b1e19; --surface-2:#23271f; --card:#20241d;
  --text:#ece7d8; --muted:#a7b39b; --border:#333a2e; --user-bg:#1d5c38;
  --shadow:0 10px 30px rgba(0,0,0,.45);
}
*{box-sizing:border-box}
body{margin:0;font-family:Inter,system-ui,-apple-system,"Segoe UI",sans-serif;
  background:var(--bg);color:var(--text);height:100dvh;display:flex;
  padding:14px;gap:14px}
.mono{font-family:"Spline Sans Mono",ui-monospace,SFMono-Regular,Menlo,monospace}
button{font:inherit;cursor:pointer;border:1px solid var(--border);
  background:var(--surface);color:var(--text);border-radius:14px;
  padding:9px 14px;transition:background .15s,transform .1s}
button:hover{background:var(--surface-2)} button:active{transform:scale(.98)}
button.primary{background:var(--primary);border-color:var(--primary);
  color:#fbf9f4;font-weight:600}
button.primary:hover{background:var(--primary-soft)}
input,select,textarea{font:inherit;color:var(--text)}
/* ---- coluna 1: sidebar de sessões ---- */
aside#sidebar{width:272px;flex:0 0 272px;background:var(--surface);
  border:1px solid var(--border);border-radius:24px;box-shadow:var(--shadow);
  display:flex;flex-direction:column;padding:18px 14px;gap:12px;overflow:hidden}
.logo{display:flex;align-items:center;gap:10px}
.logo h1{font-size:19px;margin:0}
.logo p{margin:2px 0 0;color:var(--muted);font-size:12px}
.logo .spacer{flex:1}
#theme{border-radius:50%;width:36px;height:36px;padding:0}
#new-session{width:100%;border-radius:16px;padding:12px}
#session-search{width:100%;border:1px solid var(--border);border-radius:999px;
  background:var(--bg);padding:10px 16px;outline:none}
#sessions{flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:4px}
.group-label{font-size:12px;color:var(--muted);margin:12px 4px 4px;font-weight:600}
.session{text-align:left;display:flex;align-items:center;gap:9px;border:0;
  background:transparent;border-radius:14px;padding:10px 12px;width:100%}
.session:hover{background:var(--surface-2)}
.session.active{background:var(--surface-2);font-weight:600;
  box-shadow:inset 0 0 0 1px var(--border)}
.session .name{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dot{width:8px;height:8px;border-radius:50%;background:var(--sage);flex:0 0 auto}
.dot.on{background:#3d9970;box-shadow:0 0 0 3px rgba(61,153,112,.2)}
.dot.warn{background:var(--earth)}
.side-foot{border-top:1px solid var(--border);padding-top:12px;
  display:flex;flex-direction:column;gap:6px;font-size:13px;color:var(--muted)}
#server-status{display:flex;align-items:center;gap:8px;color:var(--text)}
#api-key-row{display:none;gap:8px}
#api-key-row input{flex:1;border:1px solid var(--border);border-radius:12px;
  padding:8px 10px;background:var(--bg);outline:none;min-width:0}
/* ---- coluna 2: chat ---- */
main{flex:1;min-width:0;background:var(--surface);border:1px solid var(--border);
  border-radius:24px;box-shadow:var(--shadow);display:flex;flex-direction:column;
  overflow:hidden}
header{display:flex;align-items:center;gap:12px;padding:16px 20px;
  border-bottom:1px solid var(--border);flex-wrap:wrap}
header .title{font-weight:700;font-size:18px}
header .sub{color:var(--muted);font-size:13px}
.badge{display:inline-block;padding:3px 10px;border-radius:999px;font-size:11px;
  font-weight:700;background:var(--surface-2);color:var(--moss);
  border:1px solid var(--border)}
.badge.risk{color:var(--warn);border-color:var(--earth)}
header .spacer{flex:1}
#panel-toggle{border-radius:999px;font-weight:600}
#chat{flex:1;overflow-y:auto;padding:22px 20px;display:flex;
  flex-direction:column;gap:14px}
.msg{display:flex;gap:10px;max-width:82%}
.msg.user{align-self:flex-end;flex-direction:row-reverse}
.bubble{padding:12px 16px;border-radius:var(--radius);box-shadow:var(--shadow);
  white-space:pre-wrap;word-break:break-word;line-height:1.5}
.msg.user .bubble{background:var(--user-bg);color:var(--user-text);
  border-bottom-right-radius:6px}
.msg.agent .bubble{background:var(--card);border:1px solid var(--border);
  border-bottom-left-radius:6px}
.avatar{width:34px;height:34px;border-radius:50%;background:var(--surface-2);
  border:1px solid var(--border);display:flex;align-items:center;
  justify-content:center;flex:0 0 auto}
.meta{font-size:11px;color:var(--muted);margin-top:4px}
.msg.user .meta{text-align:right}
.typing{display:flex;gap:5px;padding:14px 16px;align-items:center}
.typing span{width:7px;height:7px;border-radius:50%;background:var(--sage);
  animation:pulse 1.2s infinite}
.typing span:nth-child(2){animation-delay:.2s}
.typing span:nth-child(3){animation-delay:.4s}
@keyframes pulse{0%,100%{opacity:.3}50%{opacity:1}}
.waiting{align-self:flex-start;display:flex;gap:8px;align-items:center;
  color:var(--muted);font-size:13px;background:var(--card);
  border:1px solid var(--border);border-radius:999px;padding:8px 14px}
/* card de aprovação detalhado (como projetado) */
.approval{align-self:stretch;background:var(--card);border:1px solid var(--border);
  border-radius:var(--radius);padding:18px;box-shadow:var(--shadow)}
.approval .head{display:flex;align-items:flex-start;gap:12px}
.approval .icon{width:40px;height:40px;border-radius:12px;flex:0 0 auto;
  background:var(--surface-2);display:flex;align-items:center;justify-content:center;
  font-size:19px}
.approval h3{margin:0;font-size:16px}
.approval .tool-line{color:var(--muted);font-size:13px;margin-top:2px}
.approval .head .spacer{flex:1}
.approval .detail{background:var(--surface-2);border:1px solid var(--border);
  border-radius:16px;padding:14px 16px;margin:14px 0;font-size:14px;
  white-space:pre-wrap;word-break:break-word;line-height:1.55}
.approval .actions{display:flex;gap:10px;flex-wrap:wrap}
.approval .actions button{border-radius:999px;padding:10px 18px;font-weight:600}
#chips{display:flex;gap:8px;flex-wrap:wrap;padding:0 20px 10px}
.chip{border-radius:999px;padding:6px 13px;font-size:13px}
#composer{padding:0 20px 20px}
#composer form{display:flex;gap:10px;align-items:flex-end;background:var(--card);
  border:1px solid var(--border);border-radius:24px;padding:10px;
  box-shadow:var(--shadow)}
#m{flex:1;border:0;background:transparent;resize:none;max-height:140px;
  padding:8px 6px;outline:none}
#send{border-radius:50%;width:42px;height:42px;padding:0;font-size:18px;flex:0 0 auto}
#error{padding:0 20px;color:var(--danger);font-size:14px}
#error:empty{display:none}
/* ---- coluna 3: painel Memória & Ferramentas ---- */
aside#panel{width:330px;flex:0 0 330px;background:var(--surface);
  border:1px solid var(--border);border-radius:24px;box-shadow:var(--shadow);
  overflow-y:auto;padding:18px 16px;display:flex;flex-direction:column;gap:22px}
aside#panel.hidden{display:none}
.panel-head{display:flex;align-items:baseline;gap:10px}
.panel-head h2{font-size:17px;margin:0}
.panel-head .sub{color:var(--muted);font-size:12px}
.panel-head .spacer{flex:1}
.count-badge{background:var(--primary);color:#fbf9f4;border-radius:999px;
  padding:2px 10px;font-size:11px;font-weight:700}
.memory-card{background:var(--card);border:1px solid var(--border);
  border-radius:16px;padding:13px 15px;margin-top:10px}
.memory-card .text{line-height:1.45;font-size:14px;word-break:break-word}
.memory-card .row{display:flex;align-items:center;gap:8px;margin-top:9px}
.tag{background:var(--surface-2);color:var(--moss);border-radius:999px;
  padding:2px 10px;font-size:11px;font-weight:700}
.memory-card .src{color:var(--muted);font-size:11px;flex:1;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.icon-btn{border:0;background:transparent;padding:4px 7px;border-radius:9px;
  color:var(--muted)}
.icon-btn:hover{background:var(--surface-2);color:var(--text)}
.empty-note{color:var(--muted);font-size:13px;margin-top:10px;line-height:1.5}
.tool-row{display:flex;align-items:center;gap:11px;padding:11px 2px;
  border-bottom:1px solid var(--border)}
.tool-row:last-child{border-bottom:0}
.tool-icon{width:34px;height:34px;border-radius:11px;background:var(--surface-2);
  display:flex;align-items:center;justify-content:center;flex:0 0 auto;font-size:16px}
.tool-info{flex:1;min-width:0}
.tool-info .name{font-weight:600;font-size:14px}
.tool-info .desc{color:var(--muted);font-size:12px;overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap}
.tool-row select{border:1px solid var(--border);background:var(--card);
  border-radius:999px;padding:6px 10px;font-size:13px;max-width:142px}
.mode-note{background:var(--surface-2);border:1px solid var(--border);
  border-radius:16px;padding:12px 14px;font-size:13px;color:var(--muted);
  line-height:1.5;margin-top:12px}
#menu-btn{display:none}
@media (max-width:1180px){
  aside#panel{position:fixed;inset:14px 14px 14px auto;z-index:30;
    box-shadow:var(--shadow)}
}
@media (max-width:760px){
  body{padding:0;gap:0}
  main{border-radius:0;border:0}
  aside#sidebar{position:fixed;inset:0 auto 0 0;z-index:40;border-radius:0;
    transform:translateX(-105%);transition:transform .2s}
  aside#sidebar.open{transform:none}
  aside#panel{inset:0 0 0 auto;width:min(92vw,350px);border-radius:0}
  .msg{max-width:94%}
  #menu-btn{display:inline-block}
}
</style>
</head>
<body>
<aside id="sidebar">
  <div class="logo">
    <svg width="38" height="38" viewBox="0 0 48 48" aria-hidden="true">
      <circle cx="24" cy="26" r="17" fill="#144227"/>
      <circle cx="18" cy="23" r="3" fill="#FBF9F4"/><circle cx="30" cy="23" r="3" fill="#FBF9F4"/>
      <path d="M24 9c0-4 3-6 6-6 0 4-2 6-6 6z" fill="#8fae94"/>
      <path d="M19 32c3 2 7 2 10 0" stroke="#FBF9F4" stroke-width="2.4" fill="none" stroke-linecap="round"/>
    </svg>
    <div><h1>Kodama</h1><p>Agente da floresta</p></div>
    <div class="spacer"></div>
    <button id="theme" type="button" aria-label="Alternar tema claro/escuro">◐</button>
  </div>
  <button id="new-session" class="primary" type="button">+ Nova sessão</button>
  <input id="session-search" type="search" placeholder="Buscar sessões…"
    aria-label="Buscar sessões">
  <nav id="sessions" aria-label="Sessões"></nav>
  <div class="side-foot">
    <div id="server-status"><span class="dot" id="status-dot"></span>
      <span id="status-text">verificando servidor…</span></div>
    <div id="brain-line" class="mono"></div>
    <div id="api-key-row">
      <input id="api-key" type="password" placeholder="API key" autocomplete="off">
      <button id="save-key" type="button">Salvar</button>
    </div>
  </div>
</aside>
<main>
  <header>
    <button id="menu-btn" type="button" aria-label="Abrir sessões">☰</button>
    <div><span class="title" id="session-title">Kodama</span>
      <span class="badge" id="memory-badge">Memória local ativa</span>
      <div class="sub" id="session-name">sessão default</div></div>
    <div class="spacer"></div>
    <span class="sub mono" id="mode-line"></span>
    <button id="panel-toggle" type="button" aria-expanded="true">Memória &amp; Ferramentas</button>
  </header>
  <section id="chat" aria-live="polite"></section>
  <div id="error" role="alert"></div>
  <div id="chips">
    <button class="chip mono" type="button" data-cmd="/status">/status</button>
    <button class="chip mono" type="button" data-cmd="/memoria ">/memoria</button>
    <button class="chip mono" type="button" data-cmd="/lembrar ">/lembrar</button>
    <button class="chip mono" type="button" data-cmd="/shell ">/shell</button>
  </div>
  <div id="composer">
    <form id="f">
      <textarea id="m" rows="1" autocomplete="off"
        placeholder="Mensagem para o Kodama… (Enter envia, Shift+Enter quebra linha)"></textarea>
      <button id="send" class="primary" type="submit" aria-label="Enviar">↑</button>
    </form>
  </div>
</main>
<aside id="panel" aria-label="Memória e ferramentas">
  <section id="memory-panel">
    <div class="panel-head"><div><h2>Memória</h2>
      <div class="sub">Fatos e preferências lembrados</div></div>
      <div class="spacer"></div>
      <span class="count-badge" id="memory-count">0 salvos</span></div>
    <div id="memory-list"></div>
  </section>
  <section id="tools-panel">
    <div class="panel-head"><div><h2>Ferramentas</h2>
      <div class="sub" id="tools-sub">capacidades conectadas</div></div></div>
    <div id="tools-list"></div>
    <div class="mode-note" id="mode-note"></div>
  </section>
</aside>
<script>
const $=id=>document.getElementById(id);
const chat=$('chat'),form=$('f'),input=$('m'),errorBox=$('error');
let sessionId=localStorage.getItem('kodama-session')||'default';
let sessions=[];let toolMode='';let lastMessage='';
const TOOL_ICONS={list_files:'🗂',read_file:'📄',search_text:'🔎',find_files:'🧭',
  git_status:'🌿',git_diff:'±',update_plan:'🗒',submit_result:'✔',
  write_file:'✎',edit_file:'✏',apply_patch:'🩹',delete_file:'🗑',
  move_file:'⇄',run_command:'▶',run_shell:'⌘'};
const PERMISSION_LABELS={always_allow:'Sempre permitir',ask_first:'Perguntar antes',
  never:'Nunca'};

function apiKey(){return sessionStorage.getItem('kodama-api-key')||''}
async function api(path,opts={}){
  const headers={'Content-Type':'application/json',...(opts.headers||{})};
  if(apiKey())headers['Authorization']='Bearer '+apiKey();
  const r=await fetch(path,{...opts,headers});
  if(r.status===401){$('api-key-row').style.display='flex';
    throw new Error('Autenticação obrigatória: informe a API key na barra lateral.')}
  const d=await r.json().catch(()=>({}));
  if(!r.ok)throw new Error(d.message||d.error||('Erro '+r.status));
  return d;
}
function avatar(){
  const d=document.createElement('div');d.className='avatar';
  d.setAttribute('aria-hidden','true');
  d.innerHTML='<svg width="20" height="20" viewBox="0 0 48 48">'
    +'<circle cx="24" cy="26" r="17" fill="#144227"/>'
    +'<circle cx="18" cy="23" r="3" fill="#FBF9F4"/>'
    +'<circle cx="30" cy="23" r="3" fill="#FBF9F4"/></svg>';
  return d;
}
function addMessage(role,text){
  const wrap=document.createElement('div');wrap.className='msg '+role;
  if(role==='agent')wrap.appendChild(avatar());
  const col=document.createElement('div');
  const bubble=document.createElement('div');bubble.className='bubble';
  bubble.textContent=text;
  const meta=document.createElement('div');meta.className='meta';
  meta.textContent=(role==='user'?'você':'Kodama')+' · '
    +new Date().toLocaleTimeString('pt-BR',{hour:'2-digit',minute:'2-digit'});
  col.append(bubble,meta);wrap.appendChild(col);chat.appendChild(wrap);
  chat.scrollTop=chat.scrollHeight;return wrap;
}
function addTyping(){
  const wrap=document.createElement('div');wrap.className='msg agent';wrap.id='typing';
  wrap.appendChild(avatar());
  const bubble=document.createElement('div');bubble.className='bubble typing';
  bubble.innerHTML='<span></span><span></span><span></span>';
  bubble.setAttribute('aria-label','Kodama pensando');
  wrap.appendChild(bubble);chat.appendChild(wrap);chat.scrollTop=chat.scrollHeight;
}
/* ---- sessões: busca + agrupamento Hoje/Ontem/Anteriores ---- */
function sessionGroup(updatedAt){
  if(!updatedAt)return'Anteriores';
  const d=new Date(updatedAt),now=new Date();
  const day=x=>new Date(x.getFullYear(),x.getMonth(),x.getDate()).getTime();
  const diff=Math.round((day(now)-day(d))/86400000);
  if(diff<=0)return'Hoje';if(diff===1)return'Ontem';return'Anteriores';
}
function renderSessions(){
  const query=$('session-search').value.trim().toLowerCase();
  const nav=$('sessions');nav.innerHTML='';
  const visible=sessions.filter(s=>!query
    ||(s.title+' '+s.session_id).toLowerCase().includes(query));
  if(!visible.length){
    const p=document.createElement('p');p.className='empty-note';
    p.textContent=query?'Nenhuma sessão encontrada.':'Nenhuma sessão ainda.';
    nav.appendChild(p);return;
  }
  for(const group of['Hoje','Ontem','Anteriores']){
    const items=visible.filter(s=>sessionGroup(s.updated_at)===group);
    if(!items.length)continue;
    const label=document.createElement('p');label.className='group-label';
    label.textContent=group;nav.appendChild(label);
    items.forEach(s=>{
      const b=document.createElement('button');b.type='button';
      b.className='session'+(s.session_id===sessionId?' active':'');
      const dot=document.createElement('span');
      dot.className='dot'+(s.session_id===sessionId?' on':'');
      const name=document.createElement('span');name.className='name';
      name.textContent=s.title||s.session_id;name.title=s.session_id;
      b.append(dot,name);
      b.onclick=()=>selectSession(s);
      nav.appendChild(b);
    });
  }
}
function selectSession(s){
  sessionId=s.session_id;localStorage.setItem('kodama-session',sessionId);
  $('session-title').textContent=s.title||'Kodama';
  $('session-name').textContent='sessão '+sessionId;
  renderSessions();$('sidebar').classList.remove('open');input.focus();
}
async function refreshSessions(){
  try{
    const d=await api('/api/sessions');
    sessions=(d.data||{}).sessions||[];
    if(!sessions.some(s=>s.session_id===sessionId))
      sessions.unshift({session_id:sessionId,title:sessionId,messages:0,
        updated_at:new Date().toISOString(),loaded:true});
    const current=sessions.find(s=>s.session_id===sessionId);
    if(current)$('session-title').textContent=current.title||'Kodama';
    renderSessions();
  }catch(e){/* status já reporta indisponibilidade */}
}
/* ---- painel direito: memória real ---- */
async function refreshMemory(){
  const list=$('memory-list');list.innerHTML='';
  try{
    const d=await api('/api/memory');
    const entries=(d.data||{}).entries||[];
    $('memory-count').textContent=entries.length
      +(entries.length===1?' salvo':' salvos');
    if(!entries.length){
      const p=document.createElement('p');p.className='empty-note';
      p.textContent='Nada guardado ainda. Use /lembrar para guardar um fato.';
      list.appendChild(p);return;
    }
    entries.forEach(entry=>list.appendChild(memoryCard(entry)));
  }catch(e){
    $('memory-count').textContent='—';
    const p=document.createElement('p');p.className='empty-note';
    p.textContent='Memória indisponível: '+e.message;list.appendChild(p);
  }
}
function memoryCard(entry){
  const card=document.createElement('div');card.className='memory-card';
  const text=document.createElement('div');text.className='text';
  text.textContent=entry.text;
  const row=document.createElement('div');row.className='row';
  if(entry.tag){
    const tag=document.createElement('span');tag.className='tag';
    tag.textContent=entry.tag;row.appendChild(tag);
  }
  const src=document.createElement('span');src.className='src mono';
  src.textContent=entry.source+(entry.at?' · '+entry.at:'');
  src.title=entry.id;row.appendChild(src);
  const edit=document.createElement('button');edit.type='button';
  edit.className='icon-btn';edit.textContent='✎';
  edit.setAttribute('aria-label','Editar memória');
  edit.onclick=async()=>{
    const novo=prompt('Editar memória:',entry.text);
    if(novo===null||!novo.trim()||novo.trim()===entry.text)return;
    try{
      await api('/api/memory/update',{method:'POST',
        body:JSON.stringify({id:entry.id,text:novo.trim()})});
      refreshMemory();
    }catch(e){errorBox.textContent=e.message}
  };
  const del=document.createElement('button');del.type='button';
  del.className='icon-btn';del.textContent='🗑';
  del.setAttribute('aria-label','Apagar memória');
  del.onclick=async()=>{
    if(!confirm('Apagar esta memória?'))return;
    try{
      await api('/api/memory/delete',{method:'POST',
        body:JSON.stringify({id:entry.id})});
      refreshMemory();
    }catch(e){errorBox.textContent=e.message}
  };
  row.append(edit,del);card.append(text,row);return card;
}
/* ---- painel direito: ferramentas reais + permissão efetiva ---- */
async function refreshTools(){
  const list=$('tools-list');list.innerHTML='';
  try{
    const d=await api('/api/tools');const data=d.data||{};
    const tools=data.tools||[];toolMode=data.mode||toolMode;
    $('tools-sub').textContent=tools.length+' capacidades conectadas';
    tools.forEach(tool=>{
      const row=document.createElement('div');row.className='tool-row';
      const icon=document.createElement('div');icon.className='tool-icon';
      icon.textContent=TOOL_ICONS[tool.name]||'•';
      icon.setAttribute('aria-hidden','true');
      const info=document.createElement('div');info.className='tool-info';
      const name=document.createElement('div');name.className='name mono';
      name.textContent=tool.name;
      const desc=document.createElement('div');desc.className='desc';
      desc.textContent='classe '+tool.action_class+' · '+(tool.description||'');
      desc.title=tool.description||'';
      info.append(name,desc);
      const select=document.createElement('select');
      select.setAttribute('aria-label','Permissão de '+tool.name);
      select.title=tool.permission_reason||'';
      for(const[value,label]of Object.entries(PERMISSION_LABELS)){
        const opt=document.createElement('option');opt.value=value;
        opt.textContent=label;opt.selected=value===tool.permission;
        select.appendChild(opt);
      }
      select.onchange=()=>{
        select.value=tool.permission;
        errorBox.textContent='A permissão é do modo global ('+toolMode
          +'), não por ferramenta. Para mudar, reinicie o agente com outro '
          +'--tool-mode ou use “Sempre permitir” numa aprovação classe B.';
      };
      row.append(icon,info,select);list.appendChild(row);
    });
    $('mode-note').textContent='Modo atual: '+toolMode+'. '
      +(data.permission_note||'');
  }catch(e){
    const p=document.createElement('p');p.className='empty-note';
    p.textContent='Ferramentas indisponíveis: '+e.message;list.appendChild(p);
  }
}
async function refreshStatus(){
  try{
    const s=await api('/api/status');
    $('status-dot').classList.add('on');
    $('status-text').textContent='servidor online';
    $('brain-line').textContent='cérebro: '+(s.brain||'—')
      +' · ferramentas: '+((s.tools||[]).length);
    toolMode=s.tool_mode||toolMode;
    $('mode-line').textContent=toolMode;
  }catch(e){
    $('status-dot').classList.remove('on');
    $('status-text').textContent='servidor indisponível';
    if(String(e.message).includes('API key'))errorBox.textContent=e.message;
  }
}
/* ---- card de aprovação detalhado ---- */
function riskLabel(actionClass){
  if(actionClass==='C')return'Risco alto · classe C';
  if(actionClass==='B')return'Risco médio · classe B';
  return'Risco baixo · classe '+(actionClass||'?');
}
async function refreshApprovals(){
  try{
    const d=await api('/api/approvals');
    document.querySelectorAll('.approval,.waiting').forEach(el=>el.remove());
    ((d.data||{}).pending||[]).forEach(p=>addApproval(p));
  }catch(e){/* complementar; erro principal já aparece */}
}
function addApproval(p){
  const card=document.createElement('div');card.className='approval';
  const head=document.createElement('div');head.className='head';
  const icon=document.createElement('div');icon.className='icon';
  icon.textContent=TOOL_ICONS[p.tool]||'⚠';icon.setAttribute('aria-hidden','true');
  const titles=document.createElement('div');
  const title=document.createElement('h3');
  title.textContent='Kodama quer executar uma ferramenta';
  const toolLine=document.createElement('div');toolLine.className='tool-line mono';
  toolLine.textContent=(p.tool||p.action||'ação')
    +(p.path?' · '+p.path:'');
  titles.append(title,toolLine);
  const spacer=document.createElement('div');spacer.className='spacer';
  const badge=document.createElement('span');badge.className='badge risk';
  badge.textContent=riskLabel(p.action_class)
    +(p.expires_at?' · expira '+new Date(p.expires_at).toLocaleTimeString('pt-BR'):'');
  head.append(icon,titles,spacer,badge);
  const detail=document.createElement('div');detail.className='detail mono';
  // Ação exata (argv/alvo/args resumidos sem conteúdo/segredo).
  const args=p.args_summary&&Object.keys(p.args_summary).length
    ?JSON.stringify(p.args_summary,null,2):'';
  detail.textContent=[p.path?'Alvo: '+p.path:'',
    p.cwd?'Diretório: '+p.cwd:'',
    Array.isArray(p.argv)?'Comando: '+p.argv.join(' '):'',
    args?'Detalhes:\\n'+args:'',
    p.reason?'Motivo: '+p.reason:'',
    'Nada é executado sem a sua aprovação.'].filter(Boolean).join('\\n');
  const actions=document.createElement('div');actions.className='actions';
  const approve=document.createElement('button');approve.type='button';
  approve.className='primary';approve.textContent='✓ Aprovar';
  const reject=document.createElement('button');reject.type='button';
  reject.textContent='✕ Rejeitar';
  const always=document.createElement('button');always.type='button';
  always.textContent='Sempre permitir (esta ferramenta e alvo)';
  always.title='Aprova e permite esta ferramenta neste alvo, nesta sessão, até expirar';
  const decide=async(kind)=>{
    // Trava de reenvio: um clique decide uma vez.
    [approve,reject,always].forEach(b=>b.disabled=true);
    try{
      if(kind==='reject'){
        await api('/api/approvals/reject',{method:'POST',
          body:JSON.stringify({approval_id:p.approval_id})});
        card.remove();document.querySelectorAll('.waiting')
          .forEach(el=>el.remove());
        addMessage('agent','Ação rejeitada — nada foi executado.');
        refreshApprovals();return;
      }
      await api('/api/approvals/approve',{method:'POST',
        body:JSON.stringify({approval_id:p.approval_id,
          always_allow:kind==='always'})});
      card.remove();document.querySelectorAll('.waiting')
        .forEach(el=>el.remove());
      if(lastMessage)await send(lastMessage,p.approval_id);
      refreshStatus();refreshTools();
    }catch(e){
      errorBox.textContent=e.message;
      [approve,reject,always].forEach(b=>b.disabled=false);
      refreshApprovals();
    }
  };
  approve.onclick=()=>decide('approve');
  reject.onclick=()=>decide('reject');
  always.onclick=()=>decide('always');
  actions.append(approve,reject);
  // [s] granular nunca para classe C.
  if(p.action_class!=='C')actions.append(always);
  card.append(head,detail,actions);
  const waiting=document.createElement('div');waiting.className='waiting';
  waiting.innerHTML='<span class="dot warn"></span> Kodama aguardando sua aprovação…';
  chat.append(card,waiting);chat.scrollTop=chat.scrollHeight;
}
let sending=false;
async function send(text,approvedId){
  if(sending&&!approvedId)return;
  sending=true;
  errorBox.textContent='';addTyping();
  try{
    const payload={message:text,session_id:sessionId};
    if(approvedId)payload.approved_id=approvedId;
    const d=await api('/api/chat',{method:'POST',body:JSON.stringify(payload)});
    $('typing')?.remove();
    addMessage('agent',d.reply||d.error||'(sem resposta)');
  }catch(e){
    $('typing')?.remove();
    errorBox.textContent='Não consegui concluir: '+e.message;
    input.value=text;
  }
  sending=false;
  refreshStatus();refreshSessions();refreshApprovals();refreshMemory();
}
form.onsubmit=async e=>{
  e.preventDefault();const text=input.value.trim();if(!text)return;
  input.value='';input.style.height='auto';lastMessage=text;
  addMessage('user',text);await send(text);
};
input.addEventListener('keydown',e=>{
  if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();form.requestSubmit()}
});
input.addEventListener('input',()=>{
  input.style.height='auto';
  input.style.height=Math.min(input.scrollHeight,140)+'px'});
document.querySelectorAll('.chip').forEach(chip=>{
  chip.onclick=()=>{input.value=chip.dataset.cmd;input.focus();
    if(chip.dataset.cmd.trim()==='/status')form.requestSubmit()}});
$('session-search').addEventListener('input',renderSessions);
$('new-session').onclick=()=>{
  sessionId='sessao-'+Date.now().toString(36);
  localStorage.setItem('kodama-session',sessionId);
  sessions.unshift({session_id:sessionId,title:'Nova sessão',messages:0,
    updated_at:new Date().toISOString(),loaded:true});
  $('session-title').textContent='Nova sessão';
  $('session-name').textContent='sessão '+sessionId;chat.innerHTML='';
  addMessage('agent','Nova sessão iniciada. Como posso ajudar?');
  renderSessions();$('sidebar').classList.remove('open');input.focus()};
$('menu-btn').onclick=()=>$('sidebar').classList.toggle('open');
$('panel-toggle').onclick=()=>{
  const panel=$('panel');panel.classList.toggle('hidden');
  $('panel-toggle').setAttribute('aria-expanded',
    String(!panel.classList.contains('hidden')))};
if(innerWidth<=1180)$('panel').classList.add('hidden');
$('save-key').onclick=()=>{
  sessionStorage.setItem('kodama-api-key',$('api-key').value.trim());
  $('api-key-row').style.display='none';errorBox.textContent='';
  refreshAll()};
function applyTheme(t){document.documentElement.dataset.theme=t;
  localStorage.setItem('kodama-theme',t)}
applyTheme(localStorage.getItem('kodama-theme')
  ||(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'));
$('theme').onclick=()=>applyTheme(
  document.documentElement.dataset.theme==='dark'?'light':'dark');
function refreshAll(){refreshStatus();refreshSessions();refreshMemory();
  refreshTools();refreshApprovals()}
$('session-name').textContent='sessão '+sessionId;
addMessage('agent','Olá! Sou o Kodama. Pergunte algo ou use os comandos abaixo.');
refreshAll();
</script>
</body>
</html>
"""
