// Turns a WhatsApp protocol message into the few fields Phoenix stores. Media files are fetched separately, on request.
const WRAPPERS = ['ephemeralMessage', 'viewOnceMessage', 'viewOnceMessageV2', 'viewOnceMessageV2Extension',
  'documentWithCaptionMessage', 'editedMessage']
const MEDIA = { imageMessage: 'image', videoMessage: 'video', audioMessage: 'audio', documentMessage: 'document',
  stickerMessage: 'sticker' }
const REVOKED = 1

const seconds = t => typeof t?.toNumber === 'function' ? t.toNumber() : Number(t)

function content(message) {
  for (let i = 0; i < 5 && message; i++) {
    const wrapper = WRAPPERS.find(name => message[name]?.message)
    if (!wrapper) return message
    message = message[wrapper].message
  }
  return message
}

function describe(message) {
  if (!message) return null
  if (message.conversation) return ['text', message.conversation]
  if (message.extendedTextMessage) return ['text', message.extendedTextMessage.text ?? '']
  for (const [key, label] of Object.entries(MEDIA)) {
    const media = message[key]
    if (media) return ['media', `<${label} omitted> ${media.caption ?? media.fileName ?? ''}`.trim()]
  }
  if (message.locationMessage) {
    const { degreesLatitude: lat, degreesLongitude: lon } = message.locationMessage
    return ['text', `<location> ${lat}, ${lon}`]
  }
  if (message.contactMessage) return ['text', `<contact card> ${message.contactMessage.displayName ?? ''}`]
  const poll = message.pollCreationMessage ?? message.pollCreationMessageV3
  if (poll) return ['text', `<poll> ${poll.name}: ${(poll.options ?? []).map(o => o.optionName).join(' | ')}`]
  return null   // reactions, key exchange and other protocol traffic
}

function mediaInfo(message) {
  for (const key of Object.keys(MEDIA)) {
    const media = message?.[key]
    if (media) return { mime: String(media.mimetype ?? '').slice(0, 100), name: String(media.fileName ?? '').slice(0, 200),
      size: seconds(media.fileLength ?? 0) }
  }
}

export function toRecord({ key, messageTimestamp, message, messageStubType, pushName }) {
  const chat = key?.remoteJid
  if (!chat || !key.id || /@(broadcast|newsletter)$/.test(chat)) return null
  const inner = content(message)
  const found = messageStubType === REVOKED ? ['deleted', 'This message was deleted'] : describe(inner)
  if (!found) return null
  const record = { chat, id: key.id, ts: seconds(messageTimestamp), from_me: Boolean(key.fromMe),
    author: key.participant || chat, pushName, kind: found[0], body: found[1] }
  const media = found[0] === 'media' && mediaInfo(inner)
  if (media) Object.assign(record, { media, raw: { key, message: inner } })   // raw is needed to download the file
  return record
}

const digits = jid => jid.endsWith('@s.whatsapp.net') ? `+${jid.split(/[:@]/)[0]}` : ''

export function personName(session, jid) {
  const phone = session.phone(jid)
  const name = session.names.get(jid) ?? session.names.get(phone)
  const number = digits(phone)
  if (name && number) return `${name} (${number})`
  return name ?? (number || `ID ${jid.split('@')[0]}`)
}

export function chatName(session, id) {
  if (id.endsWith('@g.us')) return session.names.get(id) ?? `Group ${id.split('@')[0]}`
  return personName(session, id)
}
