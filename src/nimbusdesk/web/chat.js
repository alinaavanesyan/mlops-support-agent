import {$,el,button,field,stat,nameOf,traceLink,icon} from './ui.js'
import {request,explain} from './api.js'
import {memory,knowledge,tickets,proposalCard} from './panels.js'

const root='/v1/agent', drawer=$('drawer'), query=$('query'), send=$('send')
let token='', user=null, chats=[], cid=null, current=null, sending=null, latest=null
let page=0, session=0, health=null, timer
const api=(path,options)=>request(token,root+path,options)
const errorText=e=>e instanceof TypeError?'Не удалось связаться с сервером.':e.message

function notify(text){
  clearTimeout(timer)
  $('notice').textContent=text
  $('notice').hidden=false
  timer=setTimeout(()=>$('notice').hidden=true,4200)
}
function closeNav(){$('shell').classList.remove('expanded')}
$('toggle').onclick=()=>$('shell').classList.toggle(matchMedia('(max-width:860px)').matches?'expanded':'collapsed')
$('veil').onclick=$('closeNav').onclick=closeNav
$('dismiss').onclick=()=>drawer.close()
drawer.onclick=e=>{if(e.target===drawer && e.clientX<drawer.getBoundingClientRect().left)drawer.close()}
function open(title){
  closeNav()
  $('heading').textContent=title
  const body=el('div','stack')
  $('body').replaceChildren(body)
  if(!drawer.open)drawer.showModal()
  drawer.scrollTop=0
  return body
}

async function checkHealth(){
  try{
    const res=await fetch('/health/ready',{cache:'no-store'})
    health=await res.json()
  }catch{health=null}
  const ok=health?.status==='ok'
  $('health').classList.toggle('ok',ok)
  const status=ok?'Сервис доступен':health?'Есть ограничения':'Нет соединения'
  $('health').lastElementChild.textContent=status
  $('health').setAttribute('aria-label',status)
  $('model').textContent=health?.agent_llm?.model?.replace(/-\d{4}-\d\d-\d\d$/,'').replace(/^gpt-/,'GPT-').replace(/-mini$/,' mini')||'Модель агента'
}
function environment(){
  const view=open('Состояние сервиса')
  view.append(el('p','','Проверяем подключение…'))
  checkHealth().then(()=>{
    view.replaceChildren()
    const labels={database:'PostgreSQL',vector:'pgvector',index:'Индекс документов',embeddings:'Эмбеддинги',traces:'Jaeger',nimbusdesk:'NimbusDesk API'}
    if(!health)view.append(el('p','','Нет связи с приложением. Проверьте запуск контейнеров.'))
    else{
      view.append(stat('Конфигурация',health.config_version),stat('Модель',health.agent_llm.model),
        stat('LLM',({not_configured:'Нет ключа',configured_unverified:'Ожидает первого вызова',ok:'Доступна',unavailable:'Недоступна'})[health.agent_llm.status]||health.agent_llm.status))
      for(const [key,value] of Object.entries(health.dependencies))view.append(stat(labels[key]||key,value==='ok'?'Доступно':value))
    }
    const docs=el('a','','Документация API ↗')
    docs.href='/docs';docs.target='_blank';docs.rel='noopener'
    view.append(button('Обновить',environment),docs)
  })
}
function clearChat(){
  ++page
  cid=null; latest=null; current=null
  $('title').textContent='Новый чат'
  $('home').hidden=false
  $('messages').hidden=true
  $('messages').replaceChildren()
  $('scroll').scrollTop=0
  query.value=''
  update()
  renderChats()
}
function identify(person,secret=''){
  ++session
  $('notice').hidden=true
  user=person; token=secret; chats=[]
  $('filter').value='';$('filter').hidden=true
  $('avatar').replaceChildren(user?nameOf(user.user_id)[0]:icon('user'))
  $('name').textContent=user?nameOf(user.user_id):'Войти в профиль'
  $('tenant').textContent=user?nameOf(user.tenant_id)+' · '+(user.role==='operator'?'Оператор':'Пользователь'):'Учебный стенд'
  clearChat()
  if(user)refresh()
}
function login(after){
  if(sending)return notify('Сначала завершите ответ.')
  const view=open(user?'Сменить профиль':'Войти в профиль')
  if(user)view.append(stat('Вы вошли',nameOf(user.user_id)+' · '+nameOf(user.tenant_id)),
    button('Выйти',()=>{identify(null);drawer.close()}))
  const form=el('form','stack')
  const [label,input]=field('Токен NimbusDesk','Вставьте токен пользователя')
  input.type='password';input.autocomplete='off'
  const profiles=el('select')
  for(const name of ['alice','anton','boris','olga']){
    const opt=el('option','',nameOf(name))
    opt.value=name; profiles.append(opt)
  }
  const cmd=el('code')
  const copy=button('Скопировать команду',async()=>{
    try{
      await navigator.clipboard.writeText(cmd.textContent)
      copy.textContent='Команда скопирована'
    }catch{copy.textContent='Выделите команду и скопируйте вручную'}
  })
  profiles.onchange=()=>{
    cmd.textContent='python3 tools/web_token.py '+profiles.value+' | pbcopy'
    copy.textContent='Скопировать команду'
    input.value=''
  }
  profiles.onchange()
  const submit=el('button','primary','Войти')
  const note=el('p','','Выполните команду в папке запущенного проекта на macOS. Она скопирует токен выбранного пользователя. На других системах возьмите его из NIMBUS_AUTH_TOKENS в .env.')
  const error=el('div','error')
  error.hidden=true
  form.append(el('label','','Учебный профиль',profiles),note,cmd,copy,label,
    el('small','','Используйте токен NimbusDesk. Ключ OpenAI вводить здесь нельзя. Вход действует до перезагрузки вкладки.'),error,submit)
  view.append(form)
  form.onsubmit=async e=>{
    e.preventDefault()
    const secret=input.value.trim(), expected=profiles.value
    if(!secret || /^sk-/i.test(secret)){error.hidden=false;error.textContent='Нужен токен NimbusDesk.';return}
    const draft=user?'':query.value
    submit.disabled=true;error.hidden=true
    try{
      const person=await request(secret,root+'/profile')
      if(!view.isConnected||!drawer.open)return
      if(person.user_id!==expected)throw new Error('Токен принадлежит другому профилю.')
      identify(person,secret)
      input.value=''
      query.value=draft; update()
      drawer.close()
      if(after)after()
      else query.focus()
    }catch(err){error.hidden=false;error.textContent=errorText(err)}
    finally{submit.disabled=false}
  }
}
drawer.addEventListener('close',()=>{if(!drawer.open)$('body').replaceChildren()})
function renderChats(){
  const box=$('chats')
  box.replaceChildren()
  const filter=$('filter').value.toLowerCase().trim()
  for(const chat of chats){
    const title=chat.title||'Диалог от '+new Date(chat.created_at).toLocaleDateString('ru')
    if(!title.toLowerCase().includes(filter))continue
    const b=button('',()=>loadChat(chat.conversation_id),chat.conversation_id===cid?'selected':'')
    b.append(icon('chat'),el('span','',title))
    b.title=title
    box.append(b)
  }
  if(!box.childElementCount)box.append(el('p','',!user?'Войдите, чтобы увидеть свои диалоги.':filter?'Ничего не найдено':'Здесь появятся ваши диалоги.'))
}
async function refresh(){
  const id=session
  try{
    const list=await api('/conversations')
    if(id===session){chats=list; renderChats()}
  }catch(e){if(id===session)notify(errorText(e))}
}
$('filter').oninput=renderChats
$('searchChats').onclick=()=>{
  if(!user)return login()
  const filter=$('filter')
  filter.hidden=!filter.hidden
  if(filter.hidden){filter.value='';renderChats()}else filter.focus()
}
$('new').onclick=()=>{
  if(sending)return notify('Остановите текущий ответ перед созданием чата.')
  clearChat();closeNav();query.focus()
}
function bottom(){
  $('scroll').scrollTop=$('scroll').scrollHeight
}
function message(question){
  $('home').hidden=true
  $('messages').hidden=false
  const who=el('div','who','NimbusDesk')
  const image=el('img');image.src='/web/logo.svg';image.alt='';who.prepend(image)
  const answer=el('div','answer'), progress=el('div','progress')
  const wrap=el('article','reply',who,progress,answer)
  $('messages').append(el('div','bubble',question),wrap)
  return {answer,progress,wrap}
}
function details(r){
  const view=open('Детали ответа')
  if(!r){
    view.append(el('p','','Отправьте сообщение или откройте чат, чтобы увидеть время ответа, источники и вызовы инструментов.'),
      button('Состояние сервиса',environment))
    return
  }
  const usage=r.usage||{}
  view.append(stat('Модель',r.model),stat('Конфигурация',r.config_version),
    stat('Подсказка',r.prompt_version),stat('Время ответа',r.duration!=null?(r.duration/1000).toFixed(2)+' с':null),
    stat('До первого текста',r.first!=null?(r.first/1000).toFixed(2)+' с':null),
    stat('Вызовы LLM',usage.calls),stat('Входные токены',usage.input_tokens),
    stat('Выходные токены',usage.output_tokens),stat('Оценка стоимости',usage.cost!=null?'$'+usage.cost.toFixed(6):null),
    stat('Реплики в контексте',r.history_turns),stat('Записи памяти',r.memory_count))
  if(r.reason)view.append(stat('Результат',r.reason))
  if(r.tool_results?.length)view.append(el('h3','','Инструменты'))
  for(const tool of r.tool_results||[])view.append(stat(tool.name,(tool.ok?'Успех':'Ошибка')+' · '+Math.round(tool.duration_ms)+' мс'))
  if(r.citations?.length)view.append(el('h3','','Источники'))
  for(const source of r.citations||[])view.append(el('article','card',el('b','',source.citation),el('p','article',source.quote)))
  if(r.request_id)view.append(el('small','','ID запроса'),el('code','',r.request_id))
  if(r.trace_id)view.append(traceLink(r.trace_id,user.jaeger_port))
}
function decorate(box,result){
  latest=result
  const meta=el('div','meta')
  for(const name of new Set((result.citations||[]).map(c=>c.citation)))meta.append(button(name,()=>details(result),''))
  const inspect=button('Детали ответа',()=>details(result),'link')
  inspect.prepend(icon('activity'))
  meta.append(inspect)
  if(result.trace_id)meta.append(traceLink(result.trace_id,user.jaeger_port))
  box.wrap.append(meta)
  if(result.proposal)box.wrap.append(proposalCard(api,result.proposal))
}
async function loadChat(id){
  if(sending)return notify('Остановите текущий ответ перед сменой чата.')
  closeNav()
  const seq=++page
  try{
    const data=await api('/conversations/'+id)
    if(seq!==page)return
    clearChat()
    cid=id
    $('title').textContent=data.messages[0]?.content||'Диалог'
    renderChats()
    const answers=new Map(data.messages.filter(m=>m.role==='assistant').map(m=>[m.request_id,m.content]))
    const questions=data.messages.filter(m=>m.role==='user')
    const proposals=new Set()
    const newest=data.requests.findLast(r=>r.proposal_id)?.proposal_id
    data.requests.forEach((r,i)=>{
      const box=message(questions[i].content)
      box.answer.textContent=answers.get(r.request_id)??({cancelled:'Запрос отменён.',running:'Запрос выполняется. Откройте чат позже.'}[r.state]||explain(r.reason))
      const duration=r.finished_at?Date.parse(r.finished_at)-Date.parse(r.started_at):null
      decorate(box,{...r.details,request_id:r.request_id,duration,reason:r.reason,config_version:r.config_version})
      if(r.proposal_id&&!proposals.has(r.proposal_id)){
        proposals.add(r.proposal_id)
        const slot=el('div')
        box.wrap.append(slot)
        const key=page
        api('/proposals/'+r.proposal_id).then(p=>{
          if(page!==key)return
          slot.append(proposalCard(api,p))
          if(p.proposal_id===newest&&p.state==='pending')current=p
        }).catch(()=>{slot.textContent='Предложение недоступно.'})
      }
    })
    bottom()
  }catch(e){if(seq===page)notify(errorText(e))}
}
function update(){
  send.disabled=!sending&&!query.value.trim()
  send.setAttribute('aria-label',sending?'Остановить ответ':'Отправить')
  send.replaceChildren(icon(sending?'stop':'up'))
  $('count').textContent=query.value.length>400?query.value.length+'/500':''
  query.rows=Math.min(5,Math.max(2,query.value.split('\n').length))
}
query.oninput=update
query.onkeydown=e=>{
  if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){
    e.preventDefault()
    if(!sending)$('composer').requestSubmit()
  }
}
document.querySelectorAll('[data-query]').forEach(b=>b.onclick=()=>{
  query.value=b.dataset.query;update();query.focus()
})
const labels={get_account:'Проверяю тариф',get_service_status:'Проверяю статус сервиса',
  search_knowledge:'Ищу в базе знаний',get_ticket:'Проверяю обращение',prepare_ticket:'Готовлю предложение'}
async function ask(body,key,box){
  const version=++page
  sending=new AbortController()
  query.value=''
  update()
  const start=performance.now()
  let first=null
  box.progress.textContent='Обрабатываю запрос…'
  bottom()
  try{
    const result=await api('/messages',{method:'POST',body,key,signal:sending.signal,stream:(event,data)=>{
      if(event==='started')cid=data.conversation_id
      if(event==='tool_started')box.progress.textContent=(labels[data.name]||'Выполняю действие')+'…'
      if(event==='tool_finished')box.progress.textContent='Проверяю ответ…'
      if(event==='answer_delta'){
        if(first===null&&data.text.trim())first=performance.now()-start
        box.progress.textContent=''
        box.answer.append(data.text)
        bottom()
      }
    }})
    cid=result.conversation_id
    if(result.proposal)current=result.proposal
    const failed=['error','limit_reached'].includes(result.status)
    box.answer.textContent=failed?explain(result.reason):result.answer
    decorate(box,{...result,duration:performance.now()-start,first})
    if(failed)box.wrap.append(button('Вернуть вопрос в поле',()=>{query.value=body.query;update();query.focus()},'link'))
  }catch(e){
    const cancelled=e.name==='AbortError'
    box.answer.textContent=cancelled?'Запрос остановлен.':errorText(e)
    if(!cancelled){
      const retry=button('Повторить запрос',()=>{
        if(sending||version!==page)return notify('Этот запрос уже не последний.')
        retry.remove();box.answer.replaceChildren();ask(body,key,box)
      },'link')
      box.wrap.append(retry)
    }
  }finally{
    box.progress.textContent=''
    sending=null;update();bottom();refresh()
  }
}
$('composer').onsubmit=e=>{
  e.preventDefault()
  if(sending)return sending.abort()
  const text=query.value.trim()
  if(!text)return
  if(!user)return login(()=>query.focus())
  if(health?.agent_llm?.status==='not_configured')return notify(explain('llm_not_configured'))
  if(!cid)$('title').textContent=text
  const body={query:text}
  if(cid)body.conversation_id=cid
  if(current?.state==='pending')body.proposal_id=current.proposal_id
  ask(body,crypto.randomUUID(),message(text))
}
function show(kind){
  if(kind==='health')return environment()
  if(kind==='profile')return login()
  if(kind==='details')return details(latest)
  if(!user)return login(()=>show(kind))
  if(kind==='memory')memory(open('Память'),api)
  if(kind==='knowledge')knowledge(open('База знаний'),(body)=>request(token,'/v1/knowledge/search',{method:'POST',body}))
  if(kind==='tickets')tickets(open('Обращения'),api)
}
document.querySelectorAll('[data-panel]').forEach(b=>b.onclick=()=>show(b.dataset.panel))
renderChats()
checkHealth()
update()
