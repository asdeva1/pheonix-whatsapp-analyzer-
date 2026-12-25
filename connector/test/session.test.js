// Synthetic data only. The fake socket stands in for WhatsApp's network.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { readFileSync, readdirSync } from 'node:fs'
import { LinkSession } from '../session.js'
import { createServer } from '../server.js'

const FROM = 1_000_000, TO = 2_000_000
const RAVI = '911111111111@s.whatsapp.net', GROUP = '12345-678@g.us'

function fakes() {
  const sockets = []
  const connect = async () => {
    const ev = new EventEmitter()
    const sock = { ev, loggedOut: 0, ended: 0,
      user: { id: '919000000000:3@s.whatsapp.net' },
      logout: async () => { sock.loggedOut++ }, end: () => { sock.ended++ } }
    sockets.push(sock)
    return sock
  }
  return { sockets, connect }
}

const msg = (chat, id, ts, message, extra = {}) =>
  ({ key: { remoteJid: chat, id, fromMe: false, ...extra.key }, messageTimestamp: ts, message, pushName: extra.pushName })

async function linked({ open = true, ...options } = {}) {
  const { sockets, connect } = fakes()
  let clock = 0
  const session = new LinkSession({ from: FROM, to: TO, number: '9000000000', connect, now: () => clock, ...options })
  await session.start()
  const emit = (name, data) => sockets.at(-1).ev.emit(name, data)
  if (open) emit('connection.update', { connection: 'open' })
  return { session, sockets, emit, tick: ms => { clock += ms } }
}

test('shows the QR code until the phone scans it', async () => {
  const { session, emit } = await linked({ open: false })
  emit('connection.update', { qr: 'synthetic-qr' })
  assert.equal(session.status().state, 'waiting_qr')
  assert.equal(session.qr, 'synthetic-qr')
  emit('connection.update', { connection: 'open' })
  assert.equal(session.status().state, 'syncing')
  assert.equal(session.qr, null)
})

test('keeps only messages inside the consented range', async () => {
  const { session, emit } = await linked()
  emit('connection.update', { connection: 'open' })
  emit('messaging-history.set', { chats: [], contacts: [], messages: [
    msg(RAVI, 'a', FROM - 1, { conversation: 'too early' }),
    msg(RAVI, 'b', FROM, { conversation: 'first' }),
    msg(RAVI, 'c', TO, { extendedTextMessage: { text: 'last' } }),
    msg(RAVI, 'd', TO + 1, { conversation: 'too late' }),
    msg('status@broadcast', 'e', FROM + 1, { conversation: 'a status' }),
  ] })
  assert.deepEqual(session.chats().map(c => [c.id, c.count]), [[RAVI, 2]])
  assert.deepEqual(session.collect([RAVI])[0].messages.map(m => m.body), ['first', 'last'])
})

test('returns only the chats that were chosen', async () => {
  const { session, emit } = await linked()
  emit('messaging-history.set', { chats: [{ id: GROUP, name: 'Synthetic group' }],
    contacts: [{ id: RAVI, name: 'Sample Ravi' }],
    messages: [msg(RAVI, 'a', FROM + 1, { conversation: 'private' }),
      msg(GROUP, 'b', FROM + 2, { conversation: 'in scope' }, { key: { participant: RAVI } })] })
  const out = session.collect([GROUP])
  assert.equal(out.length, 1)
  assert.equal(out[0].name, 'Synthetic group')
  assert.equal(out[0].messages[0].sender, 'Sample Ravi (+911111111111)')
  assert.ok(!JSON.stringify(out).includes('private'))
})

test('labels media and deleted messages and skips protocol messages', async () => {
  const { session, emit } = await linked()
  emit('messages.upsert', { messages: [
    msg(RAVI, 'a', FROM + 1, { imageMessage: { caption: 'receipt' } }),
    { key: { remoteJid: RAVI, id: 'b', fromMe: true }, messageTimestamp: FROM + 2, messageStubType: 1 },
    msg(RAVI, 'c', FROM + 3, { protocolMessage: {} }),
    msg(RAVI, 'a', FROM + 1, { imageMessage: { caption: 'receipt' } }),
  ] })
  assert.deepEqual(session.collect([RAVI])[0].messages.map(m => [m.kind, m.body, m.from_me]),
    [['media', '<image omitted> receipt', false], ['deleted', 'This message was deleted', true]])
})

test('is ready only after history stops arriving', async () => {
  const { session, emit, tick } = await linked()
  emit('connection.update', { connection: 'open' })
  tick(60_000)
  assert.equal(session.status().state, 'syncing', 'nothing has arrived yet')
  emit('messaging-history.set', { chats: [], contacts: [], messages: [msg(RAVI, 'a', FROM + 1, { conversation: 'x' })] })
  assert.equal(session.status().state, 'syncing')
  tick(31_000)
  assert.equal(session.status().state, 'ready')
})

test('reconnects after pairing restarts the stream', async () => {
  const { session, sockets, emit } = await linked()
  emit('connection.update', { connection: 'close', lastDisconnect: { error: { output: { statusCode: 515 } } } })
  await new Promise(setImmediate)
  assert.equal(sockets.length, 2)
  assert.notEqual(session.status().state, 'failed')
})

test('unlinks at once when another number scans the code', async () => {
  const { session, sockets, emit } = await linked({ number: '918888888888' })
  await new Promise(setImmediate)
  emit('messaging-history.set', { chats: [], contacts: [], messages: [msg(RAVI, 'a', FROM + 1, { conversation: 'x' })] })
  assert.equal(session.status().state, 'failed')
  assert.match(session.status().error, /not the number/)
  assert.equal(sockets[0].loggedOut, 1)
  assert.deepEqual(session.chats(), [])
})

test('close unlinks the device and wipes what was held', async () => {
  const { session, sockets, emit } = await linked()
  emit('connection.update', { connection: 'open' })
  emit('messages.upsert', { messages: [msg(RAVI, 'a', FROM + 1, { conversation: 'x' })] })
  assert.deepEqual(await session.close(), { unlinked: true })
  assert.equal(sockets[0].loggedOut, 1)
  assert.deepEqual(session.chats(), [])
})

test('says so when the device could not be unlinked', async () => {
  const { session, sockets, emit } = await linked()
  emit('connection.update', { connection: 'open' })
  sockets[0].logout = async () => { throw new Error('offline') }
  assert.deepEqual(await session.close(), { unlinked: false })
})

test('server refuses callers without the token', async t => {
  const { connect } = fakes()
  const server = createServer({ token: 'synthetic-token', newConnect: () => connect }).listen(0)
  t.after(() => server.close())
  const url = `http://127.0.0.1:${server.address().port}/sessions/1`
  assert.equal((await fetch(url)).status, 401)
  assert.equal((await fetch(url, { headers: { authorization: 'Bearer wrong' } })).status, 401)
  assert.equal((await fetch(url, { headers: { authorization: 'Bearer synthetic-token' } })).status, 404)
})

test('connector code never sends messages, receipts or presence', () => {
  const dir = new URL('..', import.meta.url)
  const code = readdirSync(dir).filter(f => f.endsWith('.js')).map(f => readFileSync(new URL(f, dir), 'utf8')).join('')
  assert.doesNotMatch(code, /sendMessage|relayMessage|readMessages|sendReceipt|sendPresenceUpdate|chatModify/)
  assert.match(code, /markOnlineOnConnect: false/)
})

test('keeps a media reference and downloads the file only when asked', async () => {
  const { session, emit } = await linked()
  session.sock.downloadMedia = async raw => Buffer.from(`bytes of ${raw.key.id}`)
  emit('messages.upsert', { messages: [
    msg(RAVI, 'p', FROM + 1, { imageMessage: { mimetype: 'image/jpeg', fileLength: 9, caption: 'receipt' } }),
    msg(RAVI, 't', FROM + 2, { conversation: 'text' })] })
  const [photo, text] = session.collect([RAVI])[0].messages
  assert.deepEqual(photo.media, { ref: `${RAVI}|p`, mime: 'image/jpeg', name: '', size: 9 })
  assert.equal(text.media, undefined)
  assert.equal((await session.media(photo.media.ref)).toString(), 'bytes of p')
  assert.equal(await session.media('unknown'), null)
})

test('refuses files over the size limit', async () => {
  const { session, emit } = await linked()
  session.sock.downloadMedia = async () => assert.fail('must not download')
  emit('messages.upsert', { messages: [
    msg(RAVI, 'v', FROM + 1, { videoMessage: { mimetype: 'video/mp4', fileLength: 50 * 1024 * 1024 } })] })
  assert.equal(await session.media(`${RAVI}|v`), null)
})
