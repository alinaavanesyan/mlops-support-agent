const paths = {
  plus:'M12 5v14M5 12h14', close:'M6 6l12 12M6 18 18 6',
  search:'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0M16 16l5 5',
  ticket:'M3 5h18v5a2 2 0 0 0 0 4v5H3v-5a2 2 0 0 0 0-4zM15 5v2m0 4v2m0 4v2',
  memory:'M12 6a3 3 0 0 0-6 0v1a4 4 0 0 0-2 7 4 4 0 0 0 3 5 3 3 0 0 0 5-2zm0 0a3 3 0 0 1 6 0v1a4 4 0 0 1 2 7 4 4 0 0 1-3 5 3 3 0 0 1-5-2M6 7l1 2m11-2-1 2M4 14h2l2-2m12 2h-2l-2-2',
  book:'M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14',
  panel:'M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2M9 4v16',
  activity:'M2 12h5l3-9 4 18 3-9h5', up:'M12 20V4m-7 7 7-7 7 7',
  user:'M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0M4 21q0-6 8-6t8 6',
  switch:'M8 9l4-4 4 4M8 15l4 4 4-4', arrow:'M6 18 18 6H7m11 0v11',
  layers:'M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
  folder:'M2 8V6q0-2 2-2h5l3 3h8q2 0 2 2v9q0 2-2 2H4q-2 0-2-2zM2 10h20',
  headset:'M3 12a9 9 0 1 1 18 0v5q0 4-5 4h-3M3 12h4v6H5q-2 0-2-2zM21 12h-4v6h3',
  spark:'M10 3Q11 12 19 13 11 14 10 22 9 14 1 13 9 12 10 3M19 2v6m-3-3h6',
  chat:'M6 4h12q3 0 3 3v8q0 3-3 3H9l-5 3v-3q-1-1-1-3V7q0-3 3-3',
  stop:'M6 6h12v12H6z'
}

export function icon(name){
  const ns='http://www.w3.org/2000/svg'
  const svg=document.createElementNS(ns,'svg'), path=document.createElementNS(ns,'path')
  svg.setAttribute('viewBox','0 0 24 24')
  svg.setAttribute('aria-hidden','true')
  path.setAttribute('d',paths[name])
  path.setAttribute('fill',name==='stop'?'currentColor':'none')
  path.setAttribute('stroke','currentColor')
  path.setAttribute('stroke-width','1.75')
  path.setAttribute('stroke-linecap','round')
  path.setAttribute('stroke-linejoin','round')
  svg.append(path)
  return svg
}
export const $=id=>document.getElementById(id)
export function el(tag,cls='',...children){
  const element=document.createElement(tag)
  element.className=cls
  element.append(...children)
  return element
}
export function button(text, fn, cls='outline'){
  const b=el('button',cls,text)
  b.type='button'
  b.onclick=fn
  return b
}
export const stat=(label,value)=>el('div','stat',el('span','',label),el('b','',String(value??'—')))
export function field(label,placeholder,initial='',multi=false){
  const input=el(multi?'textarea':'input')
  input.placeholder=placeholder
  input.value=initial
  input.required=true
  if(multi)input.rows=4
  return [el('label','',label,input),input]
}
export const nameOf=id=>id.charAt(0).toUpperCase()+id.slice(1)
export function traceLink(id,port){
  const a=el('a','','Открыть в Jaeger ↗')
  if(/^[a-f0-9]{32}$/.test(id)){
    a.href='http://localhost:'+Number(port)+'/trace/'+id
    a.target='_blank'
    a.rel='noopener noreferrer'
  }
  return a
}
document.querySelectorAll('[data-icon]').forEach(node=>node.prepend(icon(node.dataset.icon)))
document.querySelectorAll('[data-query]').forEach(node=>node.append(icon('arrow')))
