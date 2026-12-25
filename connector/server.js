// Small private API used by Phoenix. Every request needs the shared token.
import http from 'node:http'
import { createHash, timingSafeEqual } from 'node:crypto'
import QRCode from 'qrcode'
import { LinkSession } from './session.js'

const LIFETIME_MS = 30 * 60_000   // a forgotten session is unlinked after this
const digest = value => createHash('sha256').update(value).digest()

export function createServer({ token, newConnect }) {
  const sessions = new Map()

  async function end(id) {
    const entry = sessions.get(id)
    if (!entry) return true
    clearTimeout(entry.timer)
    sessions.delete(id)
    return (await entry.session.close()).unlinked
  }

  async function body(req) {
    let text = ''
    for await (const chunk of req) {
      text += chunk
      if (text.length > 100_000) throw new Error('too large')
    }
    return JSON.parse(text)
  }

  async function route(req, res) {
    const reply = (status, value, type = 'application/json') => {
      res.writeHead(status, { 'content-type': type, 'cache-control': 'no-store' })
      res.end(type === 'application/json' ? JSON.stringify(value) : value)
    }
    if (!timingSafeEqual(digest(req.headers.authorization ?? ''), digest(`Bearer ${token}`))) return reply(401, {})
    const [, id, action] = req.url.match(/^\/sessions\/(\d+)(?:\/(qr|collect|media))?$/) ?? []
    if (!id) return reply(404, {})

    if (req.method === 'POST' && !action) {
      const { from, to, number } = await body(req)
      await end(id)
      const session = new LinkSession({ from, to, number: String(number), connect: newConnect() })
      sessions.set(id, { session, timer: setTimeout(() => end(id), LIFETIME_MS) })
      await session.start()
      return reply(201, session.status())
    }
    const session = sessions.get(id)?.session
    if (req.method === 'DELETE' && !action) return reply(200, { unlinked: await end(id) })
    if (!session) return reply(404, {})
    if (req.method === 'GET' && !action) return reply(200, session.status())
    if (req.method === 'GET' && action === 'qr') {
      if (!session.qr) return reply(404, {})
      return reply(200, await QRCode.toString(session.qr, { type: 'svg', margin: 2 }), 'image/svg+xml')
    }
    if (req.method === 'POST' && action === 'media') {
      sessions.get(id).timer.refresh()   // copying many files takes time
      const data = await session.media(String((await body(req)).ref))
      return data ? reply(200, data, 'application/octet-stream') : reply(404, {})
    }
    if (req.method === 'POST' && action === 'collect') {
      return reply(200, { chats: session.collect((await body(req)).chats) })
    }
    return reply(404, {})
  }

  const server = http.createServer((req, res) => route(req, res).catch(() => {
    res.writeHead(500, { 'content-type': 'application/json' })
    res.end('{}')
  }))
  server.endAll = () => Promise.all([...sessions.keys()].map(end))
  return server
}
