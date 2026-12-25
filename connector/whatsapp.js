// The only file that talks to WhatsApp. Sign-in keys live in memory and are never written to disk,
// so a restart forgets the session.
import makeWASocket, { Browsers, downloadMediaMessage, initAuthCreds } from '@whiskeysockets/baileys'
import pino from 'pino'

const logger = pino({ level: 'silent' })   // library logs can contain message content

function memoryAuth() {
  const stored = new Map()
  return {
    creds: initAuthCreds(),
    keys: {
      get: async (type, ids) => Object.fromEntries(ids.map(id => [id, stored.get(`${type}:${id}`)])),
      set: async data => {
        for (const [type, entries] of Object.entries(data)) {
          for (const [id, value] of Object.entries(entries)) {
            if (value) stored.set(`${type}:${id}`, value)
            else stored.delete(`${type}:${id}`)
          }
        }
      }
    }
  }
}

export function newConnect() {
  const auth = memoryAuth()
  return async () => {
    const sock = makeWASocket({
      auth,
      logger,
      browser: Browsers.macOS('Desktop'),      // a desktop link receives more history
      syncFullHistory: true,
      shouldSyncHistoryMessage: () => true,
      markOnlineOnConnect: false,
      generateHighQualityLinkPreview: false
    })
    sock.ev.on('creds.update', update => Object.assign(auth.creds, update))
    sock.downloadMedia = raw => downloadMediaMessage(raw, 'buffer', {},
      { logger, reuploadRequest: sock.updateMediaMessage })
    return sock
  }
}
