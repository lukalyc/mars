import http from 'node:http'
import { randomUUID } from 'node:crypto'
import { mkdir, readFile, readdir, rename, rm, rmdir, stat, truncate, utimes, writeFile, appendFile } from 'node:fs/promises'
import { execFile, spawn } from 'node:child_process'
import { promisify } from 'node:util'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const exec = promisify(execFile)
const root = fileURLToPath(new URL('.', import.meta.url))
const storage = resolve(process.env.RECORDER_DATA || join(root, 'data', 'recorder'))
const pending = join(storage, 'Pending')
const priority = join(storage, 'Match Footage')
const secondary = join(storage, 'Deprioritized Footage')
await Promise.all([pending, priority, secondary].map(path => mkdir(path, { recursive: true })))
const ffmpeg = process.env.RECORDER_FFMPEG || 'ffmpeg'
const ffprobe = process.env.RECORDER_FFPROBE || 'ffprobe'
const command = { windowsHide: true, maxBuffer: 32 * 1024 * 1024 }
const sessions = new Map()
let toolsReady = false
const send = (res, code, body) => res.writeHead(code, { 'Content-Type': 'application/json' }).end(JSON.stringify(body))
const fail = (message, status = 400) => Object.assign(new Error(message), { status })

async function checkTools() {
  if (toolsReady) return
  const [encoders] = await Promise.all([exec(ffmpeg, ['-hide_banner', '-encoders'], command), exec(ffprobe, ['-version'], command)])
    .catch(() => { throw fail('Install FFmpeg and FFprobe on the tablet before recording.', 503) })
  if (!/\blibx264\b/.test(encoders.stdout)) throw fail('Use an FFmpeg build with the libx264 encoder.', 503)
  toolsReady = true
}

async function findSession(id) {
  if (sessions.has(id)) return sessions.get(id)
  if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(id ?? '')) return
  const path = join(pending, id)
  const capture = join(path, 'capture.webm')
  const info = await stat(capture).catch(error => {
    if (error.code !== 'ENOENT') throw error
  })
  if (!info?.isFile()) return
  // Another request could have recovered this session during the stat.
  if (sessions.has(id)) return sessions.get(id)
  const session = { id, path, capture, started: info.birthtime.toISOString(), bytes: info.size }
  sessions.set(id, session)
  return session
}

async function body(request, limit) {
  const chunks = []
  let size = 0
  for await (const chunk of request) {
    size += chunk.length
    if (size > limit) throw fail('Request is too large.', 413)
    chunks.push(chunk)
  }
  return Buffer.concat(chunks)
}

function cleanName(value) {
  return value.trim().normalize('NFC').replace(/[<>:"/\\|?*\x00-\x1f]/g, '-').replace(/^\.+|[. ]+$/g, '')
}

function textField(value, label, max) {
  if (typeof value !== 'string' || !value.trim() || value.trim().length > max) throw fail('Enter a valid ' + label + '.')
  return value.trim()
}

async function inspect(path) {
  const streams = await exec(ffprobe, ['-v', 'error', '-show_entries', 'stream=codec_type,width,height,avg_frame_rate,r_frame_rate', '-of', 'json', path], command)
  const tracks = JSON.parse(streams.stdout).streams
  const video = tracks.find(track => track.codec_type === 'video')
  if (!video) throw fail('The capture does not contain video.')
  const rates = [video.r_frame_rate, video.avg_frame_rate].map(value => {
    const [frames, seconds] = (value ?? '').split('/').map(Number)
    return frames / seconds
  })
  const [nominal, average] = rates
  const usableRate = rate => Number.isFinite(rate) && rate >= 1 && rate <= 60
  const fps = usableRate(nominal) && (!usableRate(average) || Math.abs(nominal - average) <= 2)
    ? nominal : rates.slice().reverse().find(usableRate) || 30
  const frameDuration = 1 / fps
  // MediaRecorder WebM can omit container duration. Read the actual video timestamps.
  const packets = await exec(ffprobe, ['-v', 'error', '-select_streams', 'v:0', '-show_entries', 'packet=pts_time,duration_time', '-of', 'csv=p=0', path], command)
  let first = Infinity
  let last = -Infinity
  for (const row of packets.stdout.trim().split(/\r?\n/)) {
    const [pts, length] = row.split(',')
    if (!pts || !Number.isFinite(Number(pts))) continue
    first = Math.min(first, Number(pts))
    last = Math.max(last, Number(pts) + (Number(length) || frameDuration))
  }
  if (!Number.isFinite(last)) throw fail('The capture does not contain video frames.')
  return { duration: last - first, fps, width: video.width, height: video.height, audio: tracks.some(track => track.codec_type === 'audio') }
}

async function publish(session, form) {
  if (session.result) return session.result
  const event = textField(form.event, 'event', 64)
  const year = form.year === undefined ? '' : form.year
  if (form.year !== undefined && (typeof year !== 'string' || !/^[1-9][0-9]{3}$/.test(year))) {
    throw fail('Enter a four-digit season year.')
  }
  const match = textField(form.match, 'match number', 24)
  const view = form.view
  if (!['Full field', 'Field-side'].includes(view)) throw fail('Choose a camera view.')
  const cleanEvent = cleanName(event)
  if (!cleanEvent || /^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)/i.test(cleanEvent)) throw fail('Use a different event name.')
  const eventFolder = year ? year + ' - ' + cleanEvent : cleanEvent
  const capture = session.capture
  const media = await inspect(capture)
  const width = Math.ceil(media.width / 2) * 2
  const height = Math.ceil(media.height / 2) * 2
  const fps = Math.round(media.fps)
  const frame = `scale=${width}:${height}:force_original_aspect_ratio=decrease,pad=${width}:${height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=${fps},format=yuv420p`
  const withCard = typeof form.card === 'string' && /^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(form.card)
  if (form.card && !withCard) throw fail('Generate the title card again.')
  const destination = media.duration >= 90 && withCard ? priority : secondary
  const directory = join(destination, eventFolder)
  await mkdir(directory, { recursive: true })
  const name = session.started.replace(/:/g, '-') + ' - Match ' + (cleanName(match) || 'footage') + ' - ' + view + ' - ' + session.id.slice(0, 8) + '.mp4'
  const target = join(directory, name)
  const output = join(session.path, 'export.mp4')
  const hasAudio = media.audio
  const intermediate = join(session.path, 'titled-video.mp4')
  const args = ['-nostdin', '-v', 'error', '-y', '-filter_threads', '2', '-filter_complex_threads', '2', '-threads', '4', '-i', capture]
  if (withCard) {
    const card = join(session.path, 'title.png')
    await writeFile(card, Buffer.from(form.card.split(',')[1], 'base64'))
    args.push('-framerate', String(fps), '-i', card)
    const filters = [
      `[1:v]tpad=stop_mode=clone:stop=${fps - 1},${frame},setpts=PTS-STARTPTS[card]`,
      `[0:v]${frame},setpts=PTS-STARTPTS[game]`,
      '[card][game]concat=n=2:v=1:a=0[video]'
    ]
    args.push('-filter_complex', filters.join(';'), '-map', '[video]')
  } else {
    args.push('-map', '0:v:0', '-vf', frame)
  }
  args.push('-c:v', 'libx264', '-threads:v', '4', '-preset', 'ultrafast', '-crf', '21')
  if (hasAudio) args.push(intermediate)
  else args.push('-movflags', '+faststart', output)
  await exec(ffmpeg, args, command)
  if (hasAudio) {
    // Encode separate tracks before muxing to avoid a stall on interleaved capture input.
    const audio = join(session.path, 'titled-audio.m4a')
    const audioFilter = withCard ? 'asetpts=PTS-STARTPTS,adelay=1000:all=1' : 'asetpts=PTS-STARTPTS'
    await exec(ffmpeg, ['-nostdin', '-v', 'error', '-y', '-i', capture, '-map', '0:a:0',
      '-af', audioFilter, '-c:a', 'aac', '-b:a', '192k', audio], command)
    await exec(ffmpeg, ['-nostdin', '-v', 'error', '-y', '-i', intermediate, '-i', audio,
      '-map', '0:v:0', '-map', '1:a:0', '-c', 'copy', '-movflags', '+faststart', output], command)
    await Promise.all([intermediate, audio].map(path => rm(path, { force: true })))
  }
  // Preserve capture order even when exports complete in a different order.
  const started = new Date(session.started)
  await utimes(output, started, started)
  await rename(output, target)
  session.result = {
    name, event: eventFolder, duration: media.duration, card: withCard,
    location: destination === priority ? 'Match Footage' : 'Deprioritized Footage'
  }
  await rm(capture, { force: true }).catch(console.error)
  await rm(join(session.path, 'title.png'), { force: true }).catch(console.error)
  await rmdir(session.path).catch(console.error)
  return session.result
}

async function footage() {
  const groups = []
  for (const [path, location] of [[priority, 'Match Footage'], [secondary, 'Deprioritized Footage']]) {
    for (const event of await readdir(path, { withFileTypes: true })) {
      if (!event.isDirectory()) continue
      const folder = join(path, event.name)
      const clips = (await readdir(folder)).filter(name => name.endsWith('.mp4')).sort().reverse()
      if (clips.length) groups.push({ location, event: event.name, clips })
    }
  }
  return groups.sort((a, b) => (a.location === b.location ? b.clips[0].localeCompare(a.clips[0]) : a.location === 'Match Footage' ? -1 : 1))
}

const assets = new Map([
  ['/x3.js', ['recorder/x3.js', 'text/javascript; charset=utf-8']],
  ['/', ['recorder/index.html', 'text/html; charset=utf-8']],
  ['/app.js', ['recorder/app.js', 'text/javascript; charset=utf-8']],
  ['/recorder.css', ['recorder/style.css', 'text/css; charset=utf-8']],
  ['/robot-stars.svg', ['recorder/robot-stars.svg', 'image/svg+xml']],
  ['/style.css', ['recorder/base.css', 'text/css; charset=utf-8']],
  ['/robonauts-logo.png', ['recorder/robonauts-logo.png', 'image/png']]
])
const service = http.createServer(async (req, res) => {
  res.setHeader('Cache-Control', 'no-store')
  res.setHeader('X-Content-Type-Options', 'nosniff')
  try {
    const port = service.address().port
    if (![ '127.0.0.1:' + port, 'localhost:' + port ].includes(req.headers.host)) throw fail('Local access only.', 403)
    const url = new URL(req.url, 'http://' + req.headers.host)
    if (req.method === 'GET') {
      if (url.pathname === '/api/library') return send(res, 200, await footage())
      if (url.pathname === '/api/pending') {
        const session = await findSession(url.searchParams.get('id'))
        return send(res, 200, { available: Boolean(session?.bytes && !session.result) })
      }
      const asset = assets.get(url.pathname)
      if (!asset) throw fail('Page not found.', 404)
      const content = await readFile(join(root, asset[0]))
      res.writeHead(200, { 'Content-Type': asset[1] }).end(content)
      return
    }
    if (req.method !== 'POST' || req.headers.origin !== url.origin) throw fail('Request must come from the local recorder.', 403)
    if (url.pathname === '/api/start') {
      await checkTools()
      const id = randomUUID()
      const path = join(pending, id)
      await mkdir(path)
      const session = { id, path, started: new Date().toISOString(), capture: join(path, 'capture.webm'), bytes: 0 }
      await writeFile(session.capture, '')
      sessions.set(id, session)
      return send(res, 201, { id })
    }
    const session = await findSession(url.searchParams.get('id'))
    if (!session) throw fail('Recording session is unavailable. Check the Pending folder for captured footage.', 404)
    if (session.busy) throw fail('The recording is busy.', 409)
    session.busy = true
    try {
      if (url.pathname === '/api/chunk') {
        if (session.result || url.searchParams.get('offset') !== String(session.bytes)) throw fail('Recording data is out of order.', 409)
        const chunk = await body(req, 32 * 1024 * 1024)
        await appendFile(session.capture, chunk).catch(async error => {
          await truncate(session.capture, session.bytes)
          throw error
        })
        session.bytes += chunk.length
        return send(res, 200, { bytes: session.bytes })
      }
      if (url.pathname === '/api/publish') {
        if (!session.bytes) throw fail('No footage was captured.')
        const form = JSON.parse(await body(req, 8 * 1024 * 1024))
        return send(res, 200, await publish(session, form))
      }
      throw fail('Page not found.', 404)
    } finally {
      session.busy = false
    }
  } catch (error) {
    if (!error.status) console.error(error.message)
    if (!res.headersSent) send(res, error.status || 500, { error: error.status ? error.message : 'Unable to finish. Captured footage remains in Pending. Check the launcher window and retry.' })
    else res.destroy()
  }
})
service.listen(Number(process.env.RECORDER_PORT ?? 1185), '127.0.0.1', () => {
  const url = 'http://127.0.0.1:' + service.address().port
  console.log('Robonauts Camera Recorder ' + url)
  if (process.argv.includes('--open') && process.platform === 'win32') {
    spawn('rundll32.exe', ['url.dll,FileProtocolHandler', url], { stdio: 'ignore', windowsHide: true })
      .on('error', error => console.error(error.message))
  }
})
