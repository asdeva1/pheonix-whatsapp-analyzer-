// Small conveniences only. Every page works without this file except the preset cards.
const presets = document.querySelectorAll('[data-question]')
presets.forEach(card => card.addEventListener('click', () => {
  const box = document.getElementById('question')
  box.value = card.dataset.question
  presets.forEach(other => other.setAttribute('aria-pressed', String(other === card)))
  box.focus()
}))
document.querySelectorAll('[data-busy]').forEach(button => button.form.addEventListener('submit', () => {
  button.textContent = button.dataset.busy
  setTimeout(() => { button.disabled = true })
}))

// Live copy status: the full panel on the link page, and a slim strip on the case's other pages.
const poll = (url, show) => {
  const tick = async () => {
    let again = true
    try {
      const reply = await fetch(url, { credentials: 'same-origin' })
      if (reply.ok && !reply.redirected) again = show(await reply.json()) !== false
    } catch {}
    if (again) setTimeout(tick, 3000)
  }
  tick()
}
const panel = document.querySelector('[data-copy][data-state="running"]')
if (panel) poll(panel.dataset.copy, p => {
  if (p.state !== 'running') { location.reload(); return false }
  for (const name of ['percent', 'done', 'copied', 'missing', 'messages', 'megabytes']) {
    panel.querySelector(`[data-f="${name}"]`).textContent = p[name].toLocaleString('en-IN')
  }
  panel.querySelector('[data-f="bar"]').value = p.done
  panel.querySelector('[data-f="eta"]').textContent = p.minutes ? `about ${p.minutes} min left` : 'estimating time…'
})
const strip = document.querySelector('[data-strip]')
if (strip) poll(strip.dataset.strip, p => {
  strip.hidden = !['running', 'paused'].includes(p.state)
  if (strip.hidden) return false
  strip.querySelector('span').textContent = p.state === 'running'
    ? `Copying files: ${p.percent}% (${p.done} of ${p.total})` : 'File copying is paused'
  strip.querySelector('progress').value = p.percent
})

// Live analysis status: the same panel and strip for a running question.
const readText = p => p.parts
  ? `Part ${p.done} of ${p.parts} read · ${p.minutes ? `about ${p.minutes} min left` : 'estimating time…'}`
  : 'Picking out the messages to read…'
const waitText = ahead => `${ahead} ${ahead === 1 ? 'analysis' : 'analyses'} ahead of you. Yours starts by itself.`
const analysis = document.querySelector('[data-analysis]')
if (analysis) {
  const find = name => analysis.querySelector(`[data-a="${name}"]`)
  const set = (name, value) => { const el = find(name); if (el) el.textContent = value }
  const pause = document.querySelector('[data-pause]')
  let paused = false
  if (pause) {
    pause.hidden = false
    pause.addEventListener('click', () => {
      paused = !paused
      pause.textContent = paused ? 'Resume live view' : 'Pause live view'
    })
  }
  poll(analysis.dataset.analysis, p => {
    if (p.state !== analysis.dataset.state || String(p.run) !== analysis.dataset.run) { location.reload(); return false }
    if (paused) return
    if (p.state === 'queued') {
      set('ahead', p.ahead)
      set('text', waitText(p.ahead))
      return
    }
    set('percent', p.percent)
    set('findings', p.findings)
    set('text', readText(p))
    const bar = find('bar')
    if (bar && p.parts) { bar.max = p.parts; bar.value = p.done }
    if (p.parts) {
      set('selected', p.selected.toLocaleString('en-IN'))
      set('parts', `${p.done} of ${p.parts}`)
      const picked = analysis.querySelector('[data-stage="picked"]')
      if (picked) { picked.className = 'done'; analysis.querySelector('[data-stage="reading"]').className = 'now' }
    }
    const list = find('latest')
    if (list && list.dataset.count !== String(p.findings)) {
      list.dataset.count = p.findings
      list.replaceChildren(...p.latest.map(f => {
        const item = document.createElement('li')
        const title = document.createElement('b')
        const meta = document.createElement('small')
        title.textContent = f.text
        meta.textContent = `${f.messages} message${f.messages === 1 ? '' : 's'}`
        const body = document.createElement('div')
        body.append(title, meta)
        item.append(body)
        return item
      }))
    }
  })
}
const analysisStrip = document.querySelector('[data-analysis-strip]')
if (analysisStrip) {
  let seen = false   // say "finished" only if it was running while this screen was open
  poll(analysisStrip.dataset.analysisStrip, p => {
    const active = p.state === 'running' || p.state === 'queued'
    analysisStrip.hidden = !active && !seen
    if (!active) {
      if (seen) {
        analysisStrip.querySelector('span').textContent = p.state === 'done' ? 'Analysis finished' : 'Analysis did not finish'
        analysisStrip.querySelector('progress').value = p.percent
        analysisStrip.href += `?run=${p.run}`
      }
      return false
    }
    seen = true
    analysisStrip.querySelector('span').textContent = p.state === 'queued'
      ? `Waiting in line: ${p.ahead} ahead of you` : `Analysing: ${p.percent}% · ${readText(p)}`
    analysisStrip.querySelector('progress').value = p.percent
  })
}

// A package can be bigger than an upload may be, so its hash is worked out here and only the hash is sent.
document.querySelectorAll('[data-hashcheck]').forEach(form => form.addEventListener('submit', async event => {
  const picker = form.querySelector('[type=file]')
  if (!picker.files.length || !window.crypto?.subtle) return
  event.preventDefault()
  const bytes = await crypto.subtle.digest('SHA-256', await picker.files[0].arrayBuffer())
  form.querySelector('[name=digest]').value = [...new Uint8Array(bytes)].map(b => b.toString(16).padStart(2, '0')).join('')
  picker.disabled = true
  form.submit()
}))
