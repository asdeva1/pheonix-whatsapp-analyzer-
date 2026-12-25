// Small conveniences only. Every page works without this file except the preset chips.
document.querySelectorAll('[data-question]').forEach(chip => chip.addEventListener('click', () => {
  const box = document.getElementById('question')
  box.value = chip.dataset.question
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
const analysis = document.querySelector('[data-analysis]')
if (analysis) poll(analysis.dataset.analysis, p => {
  if (p.state !== 'running' || String(p.run) !== analysis.dataset.run) { location.reload(); return false }
  for (const name of ['percent', 'selected', 'findings']) {
    analysis.querySelector(`[data-a="${name}"]`).textContent = p[name].toLocaleString('en-IN')
  }
  const bar = analysis.querySelector('[data-a="bar"]')
  if (p.parts) { bar.max = p.parts; bar.value = p.done }
  analysis.querySelector('[data-a="text"]').textContent = readText(p)
})
const analysisStrip = document.querySelector('[data-analysis-strip]')
if (analysisStrip) {
  let seen = false   // say "finished" only if it was running while this screen was open
  poll(analysisStrip.dataset.analysisStrip, p => {
    const running = p.state === 'running'
    analysisStrip.hidden = !running && !seen
    if (!running) {
      if (seen) {
        analysisStrip.querySelector('span').textContent = p.state === 'done' ? 'Analysis finished' : 'Analysis did not finish'
        analysisStrip.querySelector('progress').value = p.percent
        analysisStrip.href += `?run=${p.run}`
      }
      return false
    }
    seen = true
    analysisStrip.querySelector('span').textContent = `Analysing: ${p.percent}% · ${readText(p)}`
    analysisStrip.querySelector('progress').value = p.percent
  })
}
