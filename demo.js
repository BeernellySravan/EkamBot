// The history belongs to this local demo tab. No transcript endpoint is needed.
const byId = id => document.getElementById(id)
const run = document.documentElement.dataset.run
const key = 'querymind.practice.history.v1'
const workspace = document.querySelector('.workspace')
const chat = byId('chat')
const search = byId('search')
const input = byId('question')
const form = byId('form')
const table = byId('table')
const dialog = byId('confirm')
if (table.textContent.includes('__TABLES__')) {
  table.disabled = true
  byId('scopeHint').textContent = 'Restart run_demo.py and refresh to enable table selection.'
  document.querySelector('.source').textContent = 'PostgreSQL'
}
const pending = new Set()
const drafts = new Map()
const limit = 40
const recent = 120
let current
let threads = []

function emptyChat(scope = '') {
  return {id: crypto.randomUUID(), run, table:scope, messages: [], updated: Date.now()}
}

function restore() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key))
    if (saved && Array.isArray(saved.threads)) {
      threads = saved.threads.filter(t => t && typeof t.id === 'string' &&
        typeof t.updated === 'number' && Array.isArray(t.messages) && t.messages.length &&
        t.messages.every(m => ['mine', 'bot', 'human', 'error'].includes(m.kind) &&
          typeof m.text === 'string')).slice(0, limit)
      current = threads.find(t => t.id === saved.active && t.run === run)
      // A reload can interrupt a request. Keep its question visible.
      for (const t of threads) {
        if (t.messages.at(-1).kind === 'mine') {
          t.messages.push({kind: 'error', text: 'The page reloaded before a reply arrived. Please ask again.'})
        }
      }
    }
  } catch { /* The demo still works when tab storage is unavailable. */ }
  current ??= emptyChat()
}

function save() {
  try {
    if (!threads.length) sessionStorage.removeItem(key)
    else sessionStorage.setItem(key, JSON.stringify({active: current.id, threads}))
    byId('retention').textContent = 'Practice chats stay in this tab.'
  } catch {
    try { sessionStorage.removeItem(key) } catch {}
    byId('retention').textContent = 'History is in memory only. Refreshing will clear it.'
  }
}

function el(tag, cls, text) {
  const node = document.createElement(tag)
  if (cls) node.className = cls
  if (text !== undefined) node.textContent = text
  return node
}

function icon(id) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  const use = document.createElementNS(svg.namespaceURI, 'use')
  use.setAttribute('href', '#' + id)
  svg.setAttribute('aria-hidden','true')
  svg.append(use)
  return svg
}

function archived(t) {
  return t.run !== run || Date.now() - t.updated >= 3600000
}

function renderList() {
  const list = byId('threads')
  const term = search.value.trim().toLocaleLowerCase()
  const visible = threads.filter(t => !term || t.messages.some(m => m.text.toLocaleLowerCase().includes(term)))
  list.replaceChildren()
  byId('clear').disabled = !threads.length
  if (!visible.length) {
    list.append(el('p', 'empty', threads.length ? 'No matching chats.' :
      'Your chats will appear here after you send a question.'))
  }
  for (const t of visible) {
    const active = current.id === t.id
    const wrapper = el('div',active ? 'thread selected' : 'thread')
    const select = el('button','open')
    if (active) select.setAttribute('aria-current', 'true')
    select.onclick = () => switchChat(t)
    const summary = el('span','summary')
    const count = t.messages.filter(m => m.kind === 'mine').length
    const time = new Date(t.updated).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'})
    const title = t.title || t.messages[0].text
    const detail = pending.has(t.id) ? 'Replying…' : archived(t) ? 'Read-only' :
      count + (count === 1 ? ' question' : ' questions')
    summary.append(el('span','title',title),el('small',null,time+' · '+(t.table || 'All tables')+' · '+detail))
    select.append(icon('chat-icon'),summary)
    select.title = title
    const trash = el('button','icon')
    trash.setAttribute('aria-label','Delete chat: '+title)
    trash.title = 'Delete chat'
    trash.append(icon('trash-icon'))
    trash.onclick = () => confirmDeletion(t)
    wrapper.append(select,trash)
    list.append(wrapper)
  }
}

function bubble(text, kind='bot') {
  const label = {mine:'You', bot:'QueryMind', human:'Human handoff', error:'Demo'}[kind]
  const row = el('div','row '+kind)
  row.append(el('div','who',label),el('div','bubble',text))
  chat.append(row)
}

function renderChat() {
  table.value = current.table || ''
  chat.replaceChildren()
  if (!current.messages.length) {
    if (table.selectedOptions[0]?.dataset.counts) {
      bubble('Customer counts only. Names, phone numbers, IDs and individual records stay private.')
      chat.append(el('div','columns','Try “How many customers are there in each city?” or “Count customers by membership tier.”'))
    } else if (current.table) {
      bubble('Searching only ' + current.table + '. For questions that combine tables, choose All tables.')
      chat.append(el('div','columns','Columns · ' + (table.selectedOptions[0]?.dataset.fields || '')))
    } else {
      bubble('Ask about products, stores or orders. I can combine information across permitted tables.')
    }
  }
  if (current.trimmed) bubble('Showing the most recent messages from this chat.')
  for (const m of current.messages) bubble(m.text,m.kind)
  if (pending.has(current.id)) bubble('Checking the database…')
  byId('send').disabled = pending.has(current.id)
  form.hidden = archived(current)
  byId('archived').hidden = !form.hidden
  chat.scrollTop = chat.scrollHeight
}

function historyView(show) {
  workspace.classList.toggle('browsing',show)
  byId('toggle').setAttribute('aria-expanded',String(show))
  if (show) search.focus()
  else if (form.hidden) byId('reset').focus()
  else input.focus()
}

function resizeInput() {
  input.style.height = 'auto'
  input.style.height = Math.min(input.scrollHeight,120)+'px'
}

function switchChat(next) {
  if (input.value && threads.includes(current)) drafts.set(current.id,input.value)
  else drafts.delete(current.id)
  current = next
  input.value = drafts.get(current.id) || ''
  search.value = ''
  save()
  renderList()
  renderChat()
  historyView(false)
  resizeInput()
  chat.scrollTop=chat.scrollHeight
}

function confirmDeletion(target) {
  byId('confirmTitle').textContent = target ? 'Delete this chat?' : 'Clear chat history?'
  byId('confirmBody').textContent = target ? 'This removes the conversation from this tab.' :
    'All practice conversations in this tab will be removed.'
  byId('remove').textContent = target ? 'Delete' : 'Clear history'
  dialog.returnValue = ''
  dialog.onclose = () => {
    if (dialog.returnValue !== 'remove') return
    if (target) {
      threads = threads.filter(t => t !== target)
      drafts.delete(target.id)
    } else {
      threads = []
      drafts.clear()
    }
    if (!target || target === current) switchChat(emptyChat())
    else { save(); renderList() }
  }
  dialog.showModal()
}

byId('clear').onclick = () => confirmDeletion(null)
byId('reset').onclick = () => switchChat(emptyChat(current.table))
table.onchange = () => {
  const draft = input.value
  switchChat(emptyChat(table.value))
  input.value = draft
  resizeInput()
}
byId('toggle').onclick = () => historyView(true)
byId('close').onclick = () => historyView(false)
search.oninput = renderList
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !dialog.open && workspace.classList.contains('browsing')) historyView(false)
})
input.oninput = resizeInput
input.onkeydown = e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    form.requestSubmit()
  }
}

form.onsubmit = async e => {
  e.preventDefault()
  const t = current
  const message = input.value.trim()
  if (!message || pending.has(t.id)) return
  if (archived(t)) { renderChat(); return }
  input.value = ''
  drafts.delete(t.id)
  resizeInput()
  t.title ??= message.slice(0,100)
  t.updated = Date.now()
  t.messages.push({kind:'mine',text:message})
  threads = [t,...threads.filter(item => item !== t)]
  if (threads.length > limit) drafts.delete(threads.pop().id)
  pending.add(t.id)
  search.value = ''
  save()
  renderList()
  renderChat()
  input.focus()
  try {
    const res = await fetch('/ask', {
      method:'POST', headers:{'Content-Type':'application/json','X-Demo-Run':run},
      body: JSON.stringify({session_id:t.id,message,table:t.table || ""}),cache:'no-store'
    })
    if (res.status === 409) {
      t.run = ''
      t.messages.push({kind:'error',text:'The practice server restarted. Refresh this tab for a new chat.'})
    } else {
      if (!res.ok) throw Error()
      const reply = await res.json()
      t.messages.push({text:reply.answer,kind:reply.handoff ? 'human' : 'bot'})
    }
  } catch {
    t.messages.push({kind:'error',text:'The local API is unavailable. Check the servers and try again.'})
  } finally {
    pending.delete(t.id)
    // A user can change or remove a thread while its request is running.
    if (threads.includes(t)) {
      if (t.messages.length > recent) {
        t.messages = t.messages.slice(-recent)
        t.trimmed = true
      }
      save()
      renderList()
      if (t === current) renderChat()
    }
  }
}

restore()
renderList()
renderChat()
if (!form.hidden) input.focus()
