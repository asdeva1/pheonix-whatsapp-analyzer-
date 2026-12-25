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
