import { createServer } from './server.js'
import { newConnect } from './whatsapp.js'

const token = process.env.CONNECTOR_TOKEN
if (!token || token.length < 32) {
  console.error('Set CONNECTOR_TOKEN to a random string of at least 32 characters.')
  process.exit(1)
}
const server = createServer({ token, newConnect })
server.listen(Number(process.env.PORT || 3001), process.env.HOST || '127.0.0.1',
  () => console.log(`listening ${server.address().port}`))

let stopping
function stop() {
  stopping ??= server.endAll().finally(() => process.exit(0))   // unlink every device before stopping
}
for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(signal, stop)
// The desktop app holds our input open; if it closes or dies, stop too.
if (process.env.EXIT_ON_STDIN_CLOSE) process.stdin.on('end', stop).on('error', stop).resume()
