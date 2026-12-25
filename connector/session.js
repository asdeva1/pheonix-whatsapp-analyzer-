// One linking session. Holds messages in memory only, keeps nothing outside the consented
// date range, and reads only: nothing here writes to the account except the final unlink.
import { chatName, personName, toRecord } from './messages.js'

const IDLE_MS = 30_000          // history counts as complete after this long with nothing new
const MAX_MESSAGES = 200_000
export const MAX_MEDIA_BYTES = 16 * 1024 * 1024
const RESTART_REQUIRED = 515, LOGGED_OUT = 401

export class LinkSession {
  constructor({ from, to, number, connect, now = Date.now }) {
    Object.assign(this, { from, to, number, connect, now })
    this.state = 'starting'
    this.error = ''
    this.qr = null
    this.paired = false
    this.retries = 0
    this.wipe()
  }

  wipe() {
    this.messages = new Map()   // "chat id|message id" -> record
    this.names = new Map()      // jid -> name
    this.numbers = new Map()    // hidden (@lid) id -> phone number jid
    this.lastData = null
    this.truncated = false
  }

  async start() {
    const sock = await this.connect()
    this.sock = sock
    const on = (name, handle) => sock.ev.on(name, data => { if (this.sock === sock) handle(data) })
    on('connection.update', update => this.update(update))
    on('messaging-history.set', data => this.receive(data))
    on('messages.upsert', data => this.receive(data))
    on('contacts.upsert', contacts => this.receive({ contacts }))
    on('contacts.update', contacts => this.receive({ contacts }))
  }

  update({ qr, connection, isNewLogin, lastDisconnect }) {
    if (this.state === 'closed' || this.state === 'failed') return
    if (qr) Object.assign(this, { qr, state: 'waiting_qr' })
    if (isNewLogin) Object.assign(this, { paired: true, qr: null, state: 'syncing' })
    if (connection === 'open') {
      Object.assign(this, { paired: true, qr: null })
      if (this.rightNumber()) this.state = 'syncing'
      else this.fail('The phone that scanned is not the number in this case. It was unlinked and nothing was kept.')
    }
    if (connection === 'close') this.closed(lastDisconnect?.error?.output?.statusCode)
  }

  rightNumber() {
    const linked = String(this.sock.user?.id ?? '').split(/[:@]/)[0]
    return this.number.length >= 10 && linked.endsWith(this.number)
  }

  closed(code) {
    if (code === LOGGED_OUT) return this.fail('The device was removed on the phone.')
    if (code === RESTART_REQUIRED || (this.paired && this.retries++ < 5)) {
      this.start().catch(() => this.fail('Lost the connection to WhatsApp.'))
    } else {
      this.fail(this.paired ? 'Lost the connection to WhatsApp.' : 'The QR code expired or WhatsApp refused the connection.')
    }
  }

  fail(reason) {
    this.state = 'failed'
    this.error = reason
    this.qr = null
    this.wipe()
    this.unlinking = this.unlink()
  }

  async unlink() {
    if (!this.paired || !this.sock) {
      this.sock?.end?.()
      return true
    }
    try {
      await this.sock.logout()
      return true
    } catch {
      return false
    }
  }

  receive({ messages = [], contacts = [], chats = [], lidPnMappings = [] }) {
    if (this.state !== 'syncing') return   // nothing is kept until the number has been checked
    this.lastData = this.now()
    for (const { lid, pn } of lidPnMappings) this.numbers.set(lid, pn)
    for (const c of [...contacts, ...chats]) {
      const name = c.name || c.verifiedName || c.notify || c.displayName
      if (name) this.names.set(c.id, name)
      if (c.id?.endsWith('@lid') && c.phoneNumber) this.numbers.set(c.id, c.phoneNumber)
    }
    for (const raw of messages) {
      const { remoteJid, remoteJidAlt, participant, participantAlt } = raw.key ?? {}
      if (remoteJid?.endsWith('@lid') && remoteJidAlt) this.numbers.set(remoteJid, remoteJidAlt)
      if (participant?.endsWith('@lid') && participantAlt) this.numbers.set(participant, participantAlt)
      const record = toRecord(raw)
      if (!record || record.ts < this.from || record.ts > this.to) continue
      if (record.pushName && !record.from_me && !this.names.has(record.author)) this.names.set(record.author, record.pushName)
      if (this.messages.size >= MAX_MESSAGES) this.truncated = true
      else this.messages.set(`${record.chat}|${record.id}`, record)
    }
  }

  phone(jid) { return this.numbers.get(jid) ?? jid }

  byChat() {
    const groups = new Map()
    for (const record of this.messages.values()) {
      const id = this.phone(record.chat)
      if (!groups.has(id)) groups.set(id, [])
      groups.get(id).push(record)
    }
    return groups
  }

  chats() {
    return [...this.byChat()]
      .map(([id, records]) => ({ id, name: chatName(this, id), count: records.length }))
      .sort((a, b) => b.count - a.count)
  }

  collect(ids) {
    return [...this.byChat()].filter(([id]) => ids.includes(id)).map(([id, records]) => ({
      id,
      name: chatName(this, id),
      messages: records.sort((a, b) => a.ts - b.ts || a.id.localeCompare(b.id))
        .map(r => ({ ts: r.ts, sender: r.from_me ? '' : personName(this, r.author), from_me: r.from_me, body: r.body, kind: r.kind,
          ...(r.media && { media: { ref: `${r.chat}|${r.id}`, ...r.media } }) }))
    }))
  }

  // The file behind one message, or null when it is too large or WhatsApp no longer has it.
  async media(ref) {
    const record = this.messages.get(ref)
    if (!record?.raw || record.media.size > MAX_MEDIA_BYTES || !this.sock?.downloadMedia) return null
    try {
      const data = await this.sock.downloadMedia(record.raw)
      return data.length > MAX_MEDIA_BYTES ? null : data
    } catch {
      return null
    }
  }

  status() {
    const idle = this.state === 'syncing' && this.lastData !== null && this.messages.size > 0 &&
      this.now() - this.lastData >= IDLE_MS
    const chats = this.chats()
    return { state: idle ? 'ready' : this.state, error: this.error, truncated: this.truncated,
      count: this.messages.size, chats }
  }

  async close() {
    if (this.state !== 'failed') this.unlinking = this.unlink()
    this.state = 'closed'
    this.qr = null
    this.wipe()
    return { unlinked: await this.unlinking }
  }
}
