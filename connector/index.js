import { createServer } from './server.js'
import { newConnect } from './whatsapp.js'

const token = process.env.CONNECTOR_TOKEN
if (!token || token.length < 32) {
  console.error('Set CONNECTOR_TOKEN to a random string of at least 32 characters.')
  process.exit(1)
}
const server = createServer({ token, newConnect })
server.listen(Number(process.env.PORT || 3001), process.env.HOST || '127.0.0.1')

for (const signal of ['SIGINT', 'SIGTERM']) {
  process.once(signal, async () => {
    await server.endAll()   // unlink every device before stopping
    process.exit(0)
  })
}
