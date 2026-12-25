// The real connector service with a stand-in for WhatsApp's network. Synthetic data only.
import { EventEmitter } from 'node:events'
import { createServer } from '../connector/server.js'

const newConnect = () => async () => {
  const ev = new EventEmitter()
  setTimeout(() => ev.emit('connection.update', { qr: 'synthetic-qr' }), 50)
  setTimeout(() => {
    ev.emit('connection.update', { connection: 'open' })
    ev.emit('messaging-history.set', { messages: [{ pushName: 'Sample Vendor', messageTimestamp: 1791948720,
      key: { remoteJid: '911111111111@s.whatsapp.net', id: 'A1' }, message: { conversation: 'quotation' } }] })
  }, 400)
  return { ev, user: { id: '919000000000:1@s.whatsapp.net' }, logout: async () => {}, end() {} }
}
const server = createServer({ token: process.env.CONNECTOR_TOKEN, newConnect }).listen(0, '127.0.0.1', () =>
  console.log(server.address().port))
