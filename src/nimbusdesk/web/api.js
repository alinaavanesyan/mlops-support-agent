const errors={
  authentication_required:'Проверьте токен профиля NimbusDesk.',
  conversation_busy:'В этом чате уже выполняется запрос. Дождитесь ответа.',
  request_running:'Запрос ещё выполняется. Откройте чат через несколько секунд.',
  request_cancelled:'Запрос отменён. Отправьте вопрос заново.',
  request_failed:'Предыдущий запрос завершился с ошибкой. Отправьте вопрос заново.',
  agent_capacity_exceeded:'Все слоты заняты. Повторите запрос немного позже.',
  memory_key_exists:'Такая запись уже есть. Отредактируйте её или выберите другое имя.',
  memory_version_conflict:'Запись изменилась. Откройте память заново.',
  memory_changed:'Память изменилась. Задайте вопрос ещё раз.',
  proposal_or_key_conflict:'Предложение изменилось или подтверждение недоступно. Обновите карточку.',
  resource_not_found:'Запись не найдена или недоступна вашему профилю.',
  llm_not_configured:'В .env не задан LLM_API_KEY. Поиск по базе знаний доступен без модели.',
  llm_timeout:'Модель не ответила вовремя.',
  invalid_model_output:'Ответ модели не прошёл проверку. Попробуйте уточнить вопрос.',
  repeated_tool_call:'Агент повторил действие. Цикл остановлен, уточните запрос.',
  agent_deadline_exceeded:'Истекло время выполнения запроса.',
  tool_call_limit:'Достигнут лимит вызовов инструментов.'
}
export function explain(reason,status){
  return errors[reason] || ({401:errors.authentication_required,404:errors.resource_not_found,
    409:'Данные изменились. Обновите их и повторите действие.',
    422:'Проверьте заполнение полей.',429:errors.agent_capacity_exceeded})[status] ||
    ('Не удалось выполнить запрос. '+(typeof reason==='string'?reason:'Проверьте соединение.'))
}
export async function request(token,path,{method='GET',body,key,signal,stream}={}){
  const headers={Authorization:'Bearer '+token}
  if(body)headers['Content-Type']='application/json'
  if(key)headers['Idempotency-Key']=key
  if(stream)headers.Accept='text/event-stream'
  const response=await fetch(path,{method,signal,headers,cache:'no-store',body:JSON.stringify(body)})
  if(!response.ok){
    const err=await response.json().catch(()=>({}))
    throw new Error(explain(err.detail,response.status))
  }
  if(!stream)return response.json()
  return readStream(response.body,stream,response.headers.get('X-Trace-ID'))
}

// A network chunk can split a UTF-8 character or contain several SSE events.
export async function readStream(body,emit,trace){
  const reader=body.getReader(), decode=new TextDecoder()
  let buffer=''
  try{
    while(true){
      const {done,value}=await reader.read()
      buffer+=decode.decode(value,{stream:!done})
      const frames=buffer.split(/\r?\n\r?\n/)
      buffer=frames.pop()
      for(const frame of frames){
        const lines=frame.split(/\r?\n/)
        const event=lines.find(line=>line.startsWith('event:'))?.slice(6).trim()
        const data=lines.filter(line=>line.startsWith('data:')).map(line=>line.slice(5)).join('\n')
        if(!data)continue
        const packet=JSON.parse(data)
        if(event==='error')throw new Error(explain(packet.reason,packet.status))
        if(event==='done')return {trace_id:trace,...packet}
        emit(event,packet)
      }
      if(done)throw new Error('Поток прервался до получения полного ответа.')
    }
  }finally{reader.releaseLock()}
}
