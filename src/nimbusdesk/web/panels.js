import {el,field,stat,button} from './ui.js'

function failure(view,e){
  view.querySelector('.error')?.remove()
  view.prepend(el('div','error',e instanceof TypeError?'Нет связи с сервером.':e.message))
}

export async function memory(view,api){
  const form=el('form','card')
  const [k,key]=field('Название','Например, os')
  const [v,value]=field('Что запомнить','Я использую Linux','',true)
  key.maxLength=80;value.maxLength=500
  const save=el('button','primary','Запомнить')
  const cancel=button('Отменить изменение',reset)
  let editing=null
  function reset(){
    editing=null
    key.disabled=false
    key.value=value.value=''
    save.textContent='Запомнить'
    cancel.hidden=true
  }
  reset()
  form.append(k,v,el('small','','В названии допустимы буквы, цифры, дефис и подчёркивание.'),save,cancel)
  const list=el('div','stack')
  view.append(el('p','','Сохранённые предпочтения доступны в новых чатах этого профиля.'),form,list)
  async function load(){
    list.textContent='Загружаю записи…'
    try{
      const data=await api('/memories')
      list.replaceChildren(el('h3','','Записи · '+data.length))
      for(const fact of data){
        const actions=el('div','row')
        const edit=button('Изменить',()=>{
          editing=fact
          key.disabled=true;key.value=fact.key;value.value=fact.value
          save.textContent='Сохранить изменения';cancel.hidden=false
          value.focus();form.scrollIntoView({block:'center'})
        })
        const remove=button('Удалить',()=>{
          const confirm=button('Да, удалить',async()=>{
            confirm.disabled=true
            try{
              await api('/memories/'+encodeURIComponent(fact.key),{method:'DELETE',body:{expected_version:fact.version}})
              if(editing===fact)reset()
              await load()
            }catch(e){failure(actions.parentElement,e);confirm.disabled=false}
          },'danger')
          actions.replaceChildren(confirm,button('Отмена',()=>actions.replaceChildren(edit,remove)))
        },'danger')
        actions.append(edit,remove)
        list.append(el('article','card',stat(fact.key,'v'+fact.version),el('div','note',fact.value),actions))
      }
    }catch(e){list.replaceChildren();failure(list,e)}
  }
  form.onsubmit=async e=>{
    e.preventDefault()
    if(!value.value.trim()||!key.value.trim())return
    save.disabled=true
    form.querySelector('.error')?.remove()
    try{
      if(editing)await api('/memories/'+encodeURIComponent(editing.key),{method:'PUT',body:{value:value.value,expected_version:editing.version}})
      else await api('/memories',{method:'POST',body:{key:key.value.trim(),value:value.value}})
      reset();await load()
    }catch(err){failure(form,err)}
    finally{save.disabled=false}
  }
  await load()
}

function searchBox(view,title,placeholder,lookup){
  const form=el('form','row')
  const search=el('input')
  search.required=true;search.maxLength=500;search.placeholder=placeholder
  search.setAttribute('aria-label',placeholder)
  const go=el('button','primary','Найти')
  const results=el('div','stack')
  form.append(search,go)
  view.append(el('p','',title),form,results)
  form.onsubmit=async event=>{
    event.preventDefault()
    if(go.disabled||!search.value.trim())return
    go.disabled=true;results.textContent='Ищу…'
    try{results.replaceChildren(...await lookup(search.value.trim()))}
    catch(e){results.replaceChildren();failure(results,e)}
    finally{go.disabled=false}
  }
  search.focus()
  return results
}
export function knowledge(view,search){
  searchBox(view,'Поиск по доступным вам документам без вызова языковой модели.',
    'Например, лимит файла на Team',async query=>{
      const data=await search({query})
      if(!data.matches.length)return [el('p','','Подходящих документов нет. Уточните запрос.')]
      return data.matches.map(item=>el('article','card',
        el('small','',item.document_id+' · v'+item.version+' · Сходство '+Number(item.score).toFixed(3)),
        el('h3','',item.title),el('div','article',item.text)))
    })
}

const status={open:'Открыто',in_progress:'В работе',closed:'Закрыто',resolved:'Решено'}
export async function tickets(view,api){
  let searching=false
  async function lookup(id){
    searching=true
    if(!/^[a-z0-9][a-z0-9_-]{0,63}$/i.test(id))throw new Error('Проверьте номер обращения.')
    const t=await api('/tickets/'+id)
    return [button('← К списку',()=>{view.replaceChildren();tickets(view,api)},'link'),
      el('article','card',el('small','',t.ticket_id),el('h3','',t.subject),
        stat('Статус',status[t.status]||t.status),stat('Сервис',t.service_id),
        stat('Приоритет',t.priority),stat('Автор',t.user_id),el('div','article',t.description))]
  }
  const results=searchBox(view,'Откройте обращение или найдите его по номеру.','Номер обращения',lookup)
  try{
    const data=await api('/tickets')
    if(searching)return
    if(!data.tickets.length)results.append(el('p','','Обращений пока нет.'))
    if(data.tickets.length===20)results.append(el('small','','Показаны первые 20 обращений.'))
    for(const t of data.tickets){
      const entry=button('',async()=>{
        view.querySelector('input').value=t.ticket_id
        view.querySelector('form').requestSubmit()
      },'card')
      entry.append(el('small','',t.ticket_id+' · '+(status[t.status]||t.status)),el('b','',t.subject))
      results.append(entry)
    }
  }catch(e){if(!searching)failure(results,e)}
}

export function proposalCard(api,p){
  const card=el('article','card')
  const path='/proposals/'+p.proposal_id
  function render(){
    card.replaceChildren(el('small','','Предложение · версия '+p.version),el('h3','',p.content.subject),
      el('div','article',p.content.description),el('small','','Сервис '+p.content.service_id+' · '+p.content.priority))
    if(p.state==='confirmed'){
      card.append(el('b','','Обращение создано · '+p.ticket_id))
      return
    }
    const refresh=button('Обновить',async()=>{
      refresh.disabled=true
      try{
        const data=await api(path)
        Object.assign(p,data)
        render()
      }catch(e){failure(card,e);refresh.disabled=false}
    })
    const confirm=button('Подтвердить создание',async()=>{
      confirm.disabled=refresh.disabled=true
      try{
        const data=await api(path+'/confirm',{method:'POST',key:'web-'+p.proposal_id+'-'+p.version,
          body:{version:p.version,content_sha256:p.content_sha256}})
        p.state='confirmed';p.ticket_id=data.ticket.ticket_id
        render()
      }catch(e){failure(card,e);confirm.disabled=refresh.disabled=false}
    },'primary')
    card.append(el('small','','Проверьте текст. После подтверждения обращение будет отправлено в поддержку.'),
      el('div','row',confirm,refresh))
  }
  render()
  return card
}
