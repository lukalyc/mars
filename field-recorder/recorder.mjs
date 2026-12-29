import http from 'node:http'
import https from 'node:https'
import { createHash, createHmac, randomBytes, randomUUID, timingSafeEqual } from 'node:crypto'
import { createReadStream, existsSync } from 'node:fs'
import {
  appendFile,
  mkdir,
  readFile,
  readdir,
  rename,
  rm,
  rmdir,
  stat,
  statfs,
  truncate,
  utimes,
  writeFile
} from 'node:fs/promises'
import { execFile, spawn } from 'node:child_process'
import { promisify } from 'node:util'
import { basename, extname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { Transform } from 'node:stream'

const exec = promisify(execFile)
const root = fileURLToPath(new URL('.', import.meta.url))
const pkg = JSON.parse(await readFile(join(root, 'package.json'), 'utf8').catch(() => '{"version":"0.0.0"}'))
const appVersion = String(pkg.version || '0.0.0')

const DEFAULT_CONFIG = {
  cartUrl: 'http://10.1.18.250:8080',
  deviceId: 'field-recorder-1',
  autoPushToCart: true,
  pushDeprioritized: false,
  eventCode: '',
  pairingToken: '',
  videoEncoder: 'auto',
  dataDir: '',
  port: 1185
}

const configPath = resolve(process.env.RECORDER_CONFIG || join(root, 'recorder.config.json'))
const fileConfig = await readFile(configPath, 'utf8')
  .then(raw => JSON.parse(raw.replace(/^\uFEFF/, '')))
  .catch(error => {
    if (error.code !== 'ENOENT') console.error('Unable to read recorder config:', error.message)
    return {}
  })

const config = {
  ...DEFAULT_CONFIG,
  ...(fileConfig && typeof fileConfig === 'object' ? fileConfig : {})
}
if (Object.hasOwn(process.env, 'RECORDER_CART_URL')) {
  config.cartUrl = String(process.env.RECORDER_CART_URL || '').trim()
}
if (Object.hasOwn(process.env, 'RECORDER_DEVICE_ID')) {
  config.deviceId = String(process.env.RECORDER_DEVICE_ID || '').trim() || DEFAULT_CONFIG.deviceId
}
if (Object.hasOwn(process.env, 'RECORDER_PAIRING_TOKEN')) {
  config.pairingToken = String(process.env.RECORDER_PAIRING_TOKEN || '').trim()
}
config.cartUrl = String(config.cartUrl || '').trim().replace(/\/+$/, '')
config.pairingToken = String(config.pairingToken || '').trim()

const configuredDataDir = typeof config.dataDir === 'string' ? config.dataDir.trim() : ''
const storage = resolve(process.env.RECORDER_DATA || configuredDataDir || join(root, 'data', 'recorder'))
const pending = join(storage, 'Pending')
const priority = join(storage, 'Match Footage')
const secondary = join(storage, 'Deprioritized Footage')
const syncStatePath = join(storage, '.cart-sync-state.json')
await Promise.all([pending, priority, secondary].map(path => mkdir(path, { recursive: true })))

function resolveTool(envKey, binaryName) {
  const override = process.env[envKey]
  if (override) return override
  if (process.platform === 'win32') {
    for (const dir of [resolve(root, '..', 'bin'), 'C:\\Team118\\current\\bin', 'C:\\Team118\\bin']) {
      const candidate = join(dir, binaryName + '.exe')
      if (existsSync(candidate)) return candidate
    }
  }
  return binaryName
}

const ffmpeg = resolveTool('RECORDER_FFMPEG', 'ffmpeg')
const ffprobe = resolveTool('RECORDER_FFPROBE', 'ffprobe')
const command = { windowsHide: true, maxBuffer: 32 * 1024 * 1024 }
const sessions = new Map()
let toolsReady = false
let zscaleTonemapSupported = null
const hwEncoderProbeCache = new Map()
const failedEncoders = new Set()
let syncInFlight = null
let syncInFlightForce = false
let syncedBySha = {}

const cartStatus = {
  configured: Boolean(config.cartUrl),
  connected: false,
  pairingRequired: false,
  cartUrl: config.cartUrl || null,
  activeEventCode: null,
  activeEventYear: null,
  activeMatchLabel: null,
  activeMatchSource: null,
  activeMatchReplay: null,
  syncing: false,
  pendingCount: 0,
  syncedCount: 0,
  lastError: null,
  lastSyncedClip: null
}

const send = (res, code, body) =>
  res.writeHead(code, { 'Content-Type': 'application/json' }).end(JSON.stringify(body))
const fail = (message, status = 400) => Object.assign(new Error(message), { status })

async function loadSyncState() {
  try {
    const raw = JSON.parse((await readFile(syncStatePath, 'utf8')).replace(/^\uFEFF/, ''))
    if (raw && typeof raw === 'object' && raw.synced && typeof raw.synced === 'object') {
      syncedBySha = raw.synced
    }
  } catch (error) {
    if (error.code !== 'ENOENT') console.error('Unable to read cart sync state:', error.message)
    syncedBySha = {}
  }
  cartStatus.syncedCount = Object.keys(syncedBySha).length
}

async function saveSyncState() {
  const tmp = syncStatePath + '.partial'
  await writeFile(tmp, JSON.stringify({ schema_version: 1, synced: syncedBySha }, null, 2), 'utf8')
  await rename(tmp, syncStatePath)
  cartStatus.syncedCount = Object.keys(syncedBySha).length
}

await loadSyncState()

function getCartStatus() {
  return { ...cartStatus }
}

async function checkTools() {
  if (toolsReady) return
  const [encoders] = await Promise.all([
    exec(ffmpeg, ['-hide_banner', '-encoders'], command),
    exec(ffprobe, ['-version'], command)
  ]).catch(() => {
    throw fail('Install FFmpeg and FFprobe on the tablet before recording.', 503)
  })
  if (!/\blibx264\b/.test(encoders.stdout)) {
    throw fail('Use an FFmpeg build with the libx264 encoder.', 503)
  }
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
  if (typeof value !== 'string' || !value.trim() || value.trim().length > max) {
    throw fail('Enter a valid ' + label + '.')
  }
  return value.trim()
}

function normalizeEventCode(raw, year) {
  let cleaned = String(raw || '').trim()
  if (year) {
    const prefix = new RegExp(`^${year}[_\\s-]+`)
    cleaned = cleaned.replace(prefix, '')
  }
  cleaned = cleaned
    .replace(/\s+/g, '_')
    .replace(/[^A-Za-z0-9_-]/g, '')
    .replace(/^[-_]+|[-_]+$/g, '')
    .slice(0, 24)
  if (!cleaned || !/^[A-Za-z0-9_]/.test(cleaned)) {
    return 'EVENT'
  }
  return cleaned
}

function parseMatchLabel(raw) {
  const text = String(raw || '').trim()
  const finals = /^F\s*0*([1-3])$/i.exec(text)
  if (finals) {
    const fNum = Number(finals[1])
    return { matchType: 'E', matchNumber: 13 + fNum, matchLabel: `F${fNum}` }
  }
  const matched = /^([PQE])\s*0*([1-9]\d*)$/i.exec(text)
  if (matched) {
    const matchType = matched[1].toUpperCase()
    const matchNumber = Number(matched[2])
    return { matchType, matchNumber, matchLabel: `${matchType}${matchNumber}` }
  }
  return { matchType: null, matchNumber: null, matchLabel: cleanName(text) || 'footage' }
}

function slugifyView(view) {
  return view.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '') || 'field-side'
}

function compactUtcStamp(isoString) {
  const d = new Date(isoString)
  const pad = n => String(n).padStart(2, '0')
  return (
    String(d.getUTCFullYear()) +
    pad(d.getUTCMonth() + 1) +
    pad(d.getUTCDate()) +
    '_' +
    pad(d.getUTCHours()) +
    pad(d.getUTCMinutes()) +
    pad(d.getUTCSeconds())
  )
}

function hashFile(filePath) {
  return new Promise((resolveHash, rejectHash) => {
    const hash = createHash('sha256')
    let size = 0
    const stream = createReadStream(filePath)
    stream.on('data', chunk => {
      hash.update(chunk)
      size += chunk.length
    })
    stream.on('error', rejectHash)
    stream.on('end', () => resolveHash({ sha256: hash.digest('hex'), size_bytes: size }))
  })
}

const ZSCALE_FILTER_RE = /^\s*[TSC.]{2,3}\s+zscale\s+/m
const TONEMAP_FILTER_RE = /^\s*[TSC.]{2,3}\s+tonemap\s+/m

async function checkZscaleTonemap() {
  if (zscaleTonemapSupported !== null) return zscaleTonemapSupported
  try {
    const { stdout } = await exec(ffmpeg, ['-hide_banner', '-filters'], command)
    zscaleTonemapSupported = ZSCALE_FILTER_RE.test(stdout) && TONEMAP_FILTER_RE.test(stdout)
    return zscaleTonemapSupported
  } catch {
    return false
  }
}

const HDR_TRANSFERS = new Set(['arib-std-b67', 'smpte2084'])
const KNOWN_ZSCALE_PRIMARIES = new Set([
  'bt709', 'bt470m', 'bt470bg', 'smpte170m', 'smpte240m', 'bt2020', 'smpte431', 'smpte432'
])
const KNOWN_ZSCALE_MATRICES = new Set([
  'bt709', 'fcc', 'bt470bg', 'smpte170m', 'smpte240m', 'bt2020nc', 'bt2020c'
])

function cleanColorTag(value) {
  if (typeof value !== 'string') return null
  const cleaned = value.trim().toLowerCase()
  return cleaned && cleaned !== 'unknown' ? cleaned : null
}

function buildGameColorFilter(media, width, height, fps, supportsZscale) {
  const fit = `scale=${width}:${height}:force_original_aspect_ratio=decrease`
  const bt709Tail = `pad=${width}:${height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=${fps},format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv`
  const tin = cleanColorTag(media.colorTransfer)
  const colorRange = cleanColorTag(media.colorRange)
  const pixFmt = cleanColorTag(media.pixFmt) || ''
  const isFullRange = colorRange === 'pc' || pixFmt.startsWith('yuvj')
  if (tin && HDR_TRANSFERS.has(tin)) {
    const rawPin = cleanColorTag(media.colorPrimaries)
    const pin = rawPin && KNOWN_ZSCALE_PRIMARIES.has(rawPin) ? rawPin : 'bt2020'
    const rawMin = cleanColorTag(media.colorSpace)
    const min = rawMin && KNOWN_ZSCALE_MATRICES.has(rawMin) ? rawMin : 'bt2020nc'
    if (supportsZscale) {
      const rinOpt = isFullRange ? ':rin=full' : ''
      return (
        `zscale=tin=${tin}:pin=${pin}:min=${min}${rinOpt}:t=linear:npl=100,` +
        'format=gbrpf32le,' +
        'zscale=p=bt709,' +
        'tonemap=tonemap=hable:desat=0,' +
        'zscale=t=bt709:m=bt709:r=tv,' +
        `${fit}:out_color_matrix=bt709:out_range=tv,${bt709Tail}`
      )
    }
    console.warn(`FFmpeg lacks zscale/tonemap; preserving source HDR tags (${tin}) instead of stamping BT.709`)
    return `${fit},pad=${width}:${height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=${fps},format=yuv420p`
  }
  const inRange = isFullRange ? ':in_range=full' : ''
  return `${fit}${inRange}:out_color_matrix=bt709:out_range=tv,${bt709Tail}`
}

function normalizeVideoEncoderMode(raw) {
  const val = String(raw || 'auto').trim().toLowerCase()
  if (val === 'auto' || val === 'software' || val === 'qsv' || val === 'mf') return val
  if (val === 'libx264') return 'software'
  return 'auto'
}

function encoderArgs(encoder) {
  if (encoder === 'h264_qsv') {
    return ['-c:v', 'h264_qsv', '-preset', 'veryfast', '-global_quality', '21']
  }
  if (encoder === 'h264_mf') {
    return ['-c:v', 'h264_mf', '-rate_control', 'quality', '-quality', '77']
  }
  return ['-c:v', 'libx264', '-threads:v', '4', '-preset', 'ultrafast', '-crf', '21']
}

const H273_PRIMARIES = {
  bt709: 1, bt470m: 4, bt470bg: 5, smpte170m: 6, smpte240m: 7, bt2020: 9, smpte431: 11, smpte432: 12
}
const H273_TRANSFERS = { bt709: 1, smpte2084: 16, 'arib-std-b67': 18 }
const H273_MATRICES = {
  bt709: 1, fcc: 4, bt470bg: 5, smpte170m: 6, smpte240m: 7, bt2020nc: 9, bt2020c: 10
}

async function probeHwEncoder(encoder) {
  if (failedEncoders.has(encoder)) return false
  if (hwEncoderProbeCache.has(encoder)) return hwEncoderProbeCache.get(encoder)
  const probeFile = join(pending, `.enc-probe-${encoder}-${randomUUID().slice(0, 8)}.mp4`)
  const probeOpts = { ...command, timeout: 10000 }
  try {
    await exec(ffmpeg, [
      '-nostdin', '-v', 'error', '-y',
      '-f', 'lavfi', '-i', 'color=c=black:s=128x128:r=30:d=0.1',
      '-vf', 'format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv',
      ...encoderArgs(encoder),
      '-pix_fmt', 'yuv420p',
      '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-color_range', 'tv',
      '-bsf:v', 'h264_metadata=colour_primaries=1:transfer_characteristics=1:matrix_coefficients=1:video_full_range_flag=0',
      '-movflags', '+faststart', '-f', 'mp4', probeFile
    ], probeOpts)
    const { stdout } = await exec(ffprobe, [
      '-v', 'error', '-select_streams', 'v:0',
      '-show_entries', 'stream=codec_name,pix_fmt,color_primaries,color_transfer,color_space,color_range',
      '-of', 'json', probeFile
    ], probeOpts)
    const st = (JSON.parse(stdout).streams || [])[0] || {}
    const ok = (
      cleanColorTag(st.codec_name) === 'h264' &&
      cleanColorTag(st.pix_fmt) === 'yuv420p' &&
      cleanColorTag(st.color_primaries) === 'bt709' &&
      cleanColorTag(st.color_transfer) === 'bt709' &&
      cleanColorTag(st.color_space) === 'bt709' &&
      cleanColorTag(st.color_range) === 'tv'
    )
    hwEncoderProbeCache.set(encoder, ok)
    return ok
  } catch {
    hwEncoderProbeCache.set(encoder, false)
    return false
  } finally {
    await rm(probeFile, { force: true }).catch(() => {})
  }
}

async function resolveVideoEncoder() {
  const mode = normalizeVideoEncoderMode(config.videoEncoder)
  if (mode === 'software') return 'libx264'
  const candidates = mode === 'qsv' ? ['h264_qsv'] : mode === 'mf' ? ['h264_mf'] : ['h264_qsv', 'h264_mf']
  for (const cand of candidates) {
    if (await probeHwEncoder(cand)) return cand
  }
  return 'libx264'
}

function buildOutputVuiArgs(media, supportsZscale, encoder = 'libx264') {
  const tin = cleanColorTag(media.colorTransfer)
  if (tin && HDR_TRANSFERS.has(tin) && !supportsZscale) {
    const rawPin = cleanColorTag(media.colorPrimaries)
    const pin = rawPin && KNOWN_ZSCALE_PRIMARIES.has(rawPin) ? rawPin : 'bt2020'
    const rawMin = cleanColorTag(media.colorSpace)
    const min = rawMin && KNOWN_ZSCALE_MATRICES.has(rawMin) ? rawMin : 'bt2020nc'
    const colorRange = cleanColorTag(media.colorRange)
    const pixFmt = cleanColorTag(media.pixFmt) || ''
    const isFullRange = colorRange === 'pc' || pixFmt.startsWith('yuvj')
    const base = [
      '-colorspace', min,
      '-color_primaries', pin,
      '-color_trc', tin,
      '-color_range', isFullRange ? 'pc' : 'tv'
    ]
    if (encoder === 'libx264') {
      base.push('-x264-params', `colorprim=${pin}:transfer=${tin}:colormatrix=${min}:fullrange=${isFullRange ? 'on' : 'off'}`)
    } else if (H273_PRIMARIES[pin] && H273_TRANSFERS[tin] && H273_MATRICES[min]) {
      base.push(
        '-bsf:v',
        `h264_metadata=colour_primaries=${H273_PRIMARIES[pin]}:transfer_characteristics=${H273_TRANSFERS[tin]}:matrix_coefficients=${H273_MATRICES[min]}:video_full_range_flag=${isFullRange ? 1 : 0}`
      )
    }
    return base
  }
  const base = [
    '-colorspace', 'bt709',
    '-color_primaries', 'bt709',
    '-color_trc', 'bt709',
    '-color_range', 'tv'
  ]
  if (encoder === 'libx264') {
    base.push('-x264-params', 'colorprim=bt709:transfer=bt709:colormatrix=bt709:fullrange=off')
  } else {
    base.push('-bsf:v', 'h264_metadata=colour_primaries=1:transfer_characteristics=1:matrix_coefficients=1:video_full_range_flag=0')
  }
  return base
}

async function inspect(path) {
  const streams = await exec(
    ffprobe,
    [
      '-v', 'error',
      '-show_entries', 'stream=codec_type,width,height,avg_frame_rate,r_frame_rate,color_transfer,color_primaries,color_space,color_range,pix_fmt',
      '-of', 'json',
      path
    ],
    command
  )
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
    ? nominal
    : rates.slice().reverse().find(usableRate) || 30
  const frameDuration = 1 / fps
  // MediaRecorder WebM can omit container duration. Read the actual video timestamps.
  const packets = await exec(
    ffprobe,
    ['-v', 'error', '-select_streams', 'v:0', '-show_entries', 'packet=pts_time,duration_time', '-of', 'csv=p=0', path],
    command
  )
  let first = Infinity
  let last = -Infinity
  for (const row of packets.stdout.trim().split(/\r?\n/)) {
    const [pts, length] = row.split(',')
    if (!pts || !Number.isFinite(Number(pts))) continue
    first = Math.min(first, Number(pts))
    last = Math.max(last, Number(pts) + (Number(length) || frameDuration))
  }
  if (!Number.isFinite(last)) throw fail('The capture does not contain video frames.')
  return {
    duration: last - first,
    fps,
    width: video.width,
    height: video.height,
    audio: tracks.some(track => track.codec_type === 'audio'),
    colorTransfer: cleanColorTag(video.color_transfer),
    colorPrimaries: cleanColorTag(video.color_primaries),
    colorSpace: cleanColorTag(video.color_space),
    colorRange: cleanColorTag(video.color_range),
    pixFmt: cleanColorTag(video.pix_fmt)
  }
}

async function publish(session, form) {
  if (session.result) return session.result
  const event = textField(form.event, 'event', 64)
  const year = form.year === undefined ? String(new Date().getUTCFullYear()) : String(form.year)
  if (!/^[1-9][0-9]{3}$/.test(year)) {
    throw fail('Enter a four-digit season year.')
  }
  const matchRaw = textField(form.match, 'match number', 24)
  const view = form.view
  if (!['Full field', 'Field-side'].includes(view)) throw fail('Choose a camera view.')
  const cleanEvent = cleanName(event)
  if (!cleanEvent || /^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)/i.test(cleanEvent)) {
    throw fail('Use a different event name.')
  }
  const explicitEventCode =
    typeof form.eventCode === 'string' && form.eventCode.trim()
      ? form.eventCode.trim()
      : (typeof config.eventCode === 'string' && config.eventCode.trim() ? config.eventCode.trim() : '')
  const eventSlug = normalizeEventCode(explicitEventCode || cleanEvent, year)
  const resolvedEventCode = explicitEventCode ? normalizeEventCode(explicitEventCode, year) : null
  const eventFolder = `${year}_${eventSlug}`
  const parsedMatch = parseMatchLabel(matchRaw)
  const safeMatch = parsedMatch.matchLabel.replace(/[^A-Za-z0-9_-]/g, '-').replace(/^-+|-+$/g, '') || 'footage'
  const viewSlug = slugifyView(view)

  const capture = session.capture
  const media = await inspect(capture)
  const width = Math.ceil(media.width / 2) * 2
  const height = Math.ceil(media.height / 2) * 2
  const fps = Math.round(media.fps)
  const isHdr = Boolean(media.colorTransfer && HDR_TRANSFERS.has(media.colorTransfer))
  const supportsZscale = isHdr ? await checkZscaleTonemap() : false
  const preserveUntonemappedHdr = isHdr && !supportsZscale
  const cardFrame = preserveUntonemappedHdr
    ? `scale=${width}:${height}:force_original_aspect_ratio=decrease,pad=${width}:${height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=${fps},format=yuv420p`
    : `scale=${width}:${height}:force_original_aspect_ratio=decrease:out_color_matrix=bt709:out_range=tv,pad=${width}:${height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=${fps},format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv`
  const gameFrame = buildGameColorFilter(media, width, height, fps, supportsZscale)
  const withCard = typeof form.card === 'string' && /^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(form.card)
  if (form.card && !withCard) throw fail('Generate the title card again.')
  const destination = media.duration >= 90 && withCard ? priority : secondary
  const location = destination === priority ? 'Match Footage' : 'Deprioritized Footage'
  const directory = join(destination, eventFolder)
  await mkdir(directory, { recursive: true })

  const stamp = compactUtcStamp(session.started)
  const name = `${stamp}_${eventSlug}_${safeMatch}_${viewSlug}_${session.id.slice(0, 8)}.mp4`
  const stem = name.slice(0, -extname(name).length)
  const target = join(directory, name)
  const sidecarPath = join(directory, `${stem}.match.json`)
  const sidecarTmp = `${sidecarPath}.partial`
  const output = join(session.path, 'export.mp4')
  const hasAudio = media.audio
  const intermediate = join(session.path, 'titled-video.mp4')
  const baseArgs = ['-nostdin', '-v', 'error', '-y', '-filter_threads', '2', '-filter_complex_threads', '2', '-threads', '4', '-i', capture]
  if (withCard) {
    baseArgs.push('-framerate', String(fps), '-i', join(session.path, 'title.png'))
    const filters = [
      `[1:v]tpad=stop_mode=clone:stop=${fps - 1},${cardFrame},setpts=PTS-STARTPTS[card]`,
      `[0:v]${gameFrame},setpts=PTS-STARTPTS[game]`,
      '[card][game]concat=n=2:v=1:a=0[video]'
    ]
    baseArgs.push('-filter_complex', filters.join(';'), '-map', '[video]')
  } else {
    baseArgs.push('-map', '0:v:0', '-vf', gameFrame)
  }
  const buildEncodeArgs = encoder => [
    ...baseArgs,
    ...encoderArgs(encoder),
    '-pix_fmt', 'yuv420p',
    ...buildOutputVuiArgs(media, supportsZscale, encoder),
    ...(hasAudio ? [intermediate] : ['-movflags', '+faststart', output])
  ]
  const cardPath = join(session.path, 'title.png')
  const chosenEncoder = await resolveVideoEncoder()
  const audio = join(session.path, 'titled-audio.m4a')
  let publishedOk = false
  try {
    if (withCard) {
      await writeFile(cardPath, Buffer.from(form.card.split(',')[1], 'base64'))
    }
    try {
      await exec(ffmpeg, buildEncodeArgs(chosenEncoder), command)
    } catch (encodeError) {
      if (await isDiskFullFailure(encodeError)) {
        throw fail('Disk is full on this tablet while exporting. Captured footage remains in Pending. Free space and retry.', 507)
      }
      if (chosenEncoder === 'libx264') throw encodeError
      console.warn(`Hardware encoder ${chosenEncoder} failed; demoting and retrying with libx264: ${encodeError.message}`)
      failedEncoders.add(chosenEncoder)
      await rm(hasAudio ? intermediate : output, { force: true }).catch(() => {})
      try {
        await exec(ffmpeg, buildEncodeArgs('libx264'), command)
      } catch (retryError) {
        if (await isDiskFullFailure(retryError)) {
          throw fail('Disk is full on this tablet while exporting. Captured footage remains in Pending. Free space and retry.', 507)
        }
        throw retryError
      }
    }
    if (hasAudio) {
      // Encode separate tracks before muxing to avoid a stall on interleaved capture input.
      const audioFilter = withCard ? 'asetpts=PTS-STARTPTS,adelay=1000:all=1' : 'asetpts=PTS-STARTPTS'
      try {
        await exec(ffmpeg, ['-nostdin', '-v', 'error', '-y', '-i', capture, '-map', '0:a:0',
          '-af', audioFilter, '-c:a', 'aac', '-b:a', '192k', audio], command)
        await exec(ffmpeg, ['-nostdin', '-v', 'error', '-y', '-i', intermediate, '-i', audio,
          '-map', '0:v:0', '-map', '1:a:0', '-c', 'copy', '-movflags', '+faststart', output], command)
      } catch (muxError) {
        if (await isDiskFullFailure(muxError)) {
          throw fail('Disk is full on this tablet while exporting. Captured footage remains in Pending. Free space and retry.', 507)
        }
        throw muxError
      }
    }

    // Preserve capture order even when exports complete in a different order.
    const started = new Date(session.started)
    await utimes(output, started, started)
    const { sha256, size_bytes } = await hashFile(output)
    const sidecar = {
      schema_version: 1,
      event_code: resolvedEventCode,
      event_display_name: event,
      season_year: Number(year),
      match_label: parsedMatch.matchLabel,
      match_type: parsedMatch.matchType,
      match_number: parsedMatch.matchNumber,
      camera_view: view,
      view_slug: viewSlug,
      recorded_at_utc: session.started,
      duration_seconds: Number(media.duration.toFixed(3)),
      title_card_seconds: withCard ? 1.0 : 0.0,
      has_audio: hasAudio,
      sha256,
      size_bytes,
      source_app: 'mars-field-recorder',
      source_version: appVersion,
      location
    }
    await writeFile(sidecarTmp, JSON.stringify(sidecar, null, 2), 'utf8')
    await rename(sidecarTmp, sidecarPath)
    try {
      await rename(output, target)
    } catch (renameErr) {
      await rm(sidecarPath, { force: true }).catch(() => {})
      throw renameErr
    }
    publishedOk = true

    session.result = {
      name,
      event: eventFolder,
      event_slug: eventSlug,
      event_code: resolvedEventCode,
      duration: media.duration,
      card: withCard,
      title_card_seconds: sidecar.title_card_seconds,
      camera_view: view,
      sha256,
      size_bytes,
      sidecar: `${stem}.match.json`,
      location
    }
  } finally {
    const temps = [intermediate, audio, cardPath, sidecarTmp]
    if (!publishedOk) temps.push(output)
    await Promise.all(temps.map(path => rm(path, { force: true }).catch(() => {})))
  }
  await rm(capture, { force: true }).catch(console.error)
  await rmdir(session.path).catch(console.error)

  if (config.cartUrl && config.autoPushToCart) {
    void triggerCartSync()
  }
  return session.result
}

async function listExportedClips() {
  const roots = [[priority, 'Match Footage']]
  if (config.pushDeprioritized) {
    roots.push([secondary, 'Deprioritized Footage'])
  }
  const clips = []
  for (const [baseDir, location] of roots) {
    const events = await readdir(baseDir, { withFileTypes: true }).catch(() => [])
    for (const event of events) {
      if (!event.isDirectory() || event.name.startsWith('.')) continue
      const folder = join(baseDir, event.name)
      const entries = await readdir(folder, { withFileTypes: true }).catch(() => [])
      for (const entry of entries) {
        if (!entry.isFile() || !/\.(mp4|mov|m4v|webm|mkv)$/i.test(entry.name) || entry.name.startsWith('.')) {
          continue
        }
        const filePath = join(folder, entry.name)
        const info = await stat(filePath).catch(() => null)
        if (!info || info.size <= 0) continue
        const sidecarPath = join(folder, entry.name.slice(0, -extname(entry.name).length) + '.match.json')
        let sidecar = null
        try {
          sidecar = JSON.parse((await readFile(sidecarPath, 'utf8')).replace(/^\uFEFF/, ''))
        } catch {
          sidecar = null
        }
        clips.push({
          name: entry.name,
          location,
          eventFolder: event.name,
          filePath,
          mtimeMs: info.mtimeMs,
          sizeBytes: info.size,
          sidecar
        })
      }
    }
  }
  clips.sort((a, b) => b.mtimeMs - a.mtimeMs || b.name.localeCompare(a.name))
  return clips
}

function httpGetJson(urlString, timeoutMs = 1500) {
  return new Promise((resolveReq, rejectReq) => {
    const parsed = new URL(urlString)
    const client = parsed.protocol === 'https:' ? https : http
    const req = client.request(
      parsed,
      { method: 'GET', timeout: timeoutMs, headers: { Accept: 'application/json' } },
      res => {
        const chunks = []
        res.on('data', chunk => chunks.push(chunk))
        res.on('end', () => {
          const text = Buffer.concat(chunks).toString('utf8')
          if (res.statusCode < 200 || res.statusCode >= 300) {
            return rejectReq(new Error(`HTTP ${res.statusCode}`))
          }
          try {
            resolveReq(JSON.parse(text))
          } catch (error) {
            rejectReq(error)
          }
        })
      }
    )
    req.on('timeout', () => {
      req.destroy(new Error('timeout'))
    })
    req.on('error', rejectReq)
    req.end()
  })
}

const PAIRING_NONCE_HEADER = 'X-Team118-Pair-Nonce'
const PAIRING_CHALLENGE_HEADER = 'X-Team118-Pair-Challenge'
const PAIRING_BODY_SHA256_HEADER = 'X-Team118-Pair-Body-Sha256'
const PAIRING_SIGNATURE_HEADER = 'X-Team118-Pair-Signature'
const CART_PROOF_CONTEXT = 'team118-cart-proof-v2'
const PIT_REQUEST_CONTEXT = 'team118-pit-request-v2'
const PAIRING_HEX_RE = /^[0-9a-f]{32,128}$/
const PAIRING_VERIFY_ERROR = 'Cart Hub pairing verification failed (check pairingToken)'
const PAIRING_REQUIRED_ERROR = 'Cart Hub requires pairingToken in Field Recorder config'

function isValidPairingHex(value) {
  return typeof value === 'string' && PAIRING_HEX_RE.test(value)
}

function hmacHex(token, message) {
  return createHmac('sha256', Buffer.from(token, 'utf8'))
    .update(message, 'utf8')
    .digest('hex')
}

function timingSafeHexEqual(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string') return false
  const left = a.trim().toLowerCase()
  const right = b.trim().toLowerCase()
  if (!left || !right || left.length !== right.length) return false
  if (!/^[0-9a-f]+$/.test(left) || !/^[0-9a-f]+$/.test(right)) return false
  return timingSafeEqual(Buffer.from(left, 'utf8'), Buffer.from(right, 'utf8'))
}

function computeCartProof(token, challenge) {
  const cleanToken = String(token || '').trim()
  if (!cleanToken || !isValidPairingHex(challenge)) return ''
  return hmacHex(cleanToken, `${CART_PROOF_CONTEXT}\n${challenge}`)
}

function computeRequestSig(token, nonce, method, decodedPath, rawQuery, bodySha256, challenge) {
  const cleanToken = String(token || '').trim()
  if (!cleanToken || !isValidPairingHex(nonce)) return ''
  const message = `${PIT_REQUEST_CONTEXT}\n${nonce}\n${String(method || '').toUpperCase()}\n${decodedPath}\n${rawQuery}\n${bodySha256}\n${challenge}`
  return hmacHex(cleanToken, message)
}

async function hashMultipartBody(fieldParts, fileHeader, filePath, expectedFileSize, footer) {
  const hash = createHash('sha256')
  for (const buf of fieldParts) hash.update(buf)
  hash.update(fileHeader)
  let streamedBytes = 0
  await new Promise((resolveHash, rejectHash) => {
    const stream = createReadStream(filePath)
    stream.on('data', chunk => {
      streamedBytes += chunk.length
      hash.update(chunk)
    })
    stream.on('error', rejectHash)
    stream.on('end', resolveHash)
  })
  if (streamedBytes !== expectedFileSize) {
    throw new Error(`File size changed while hashing ${basename(filePath)} (${streamedBytes} !== ${expectedFileSize})`)
  }
  hash.update(footer)
  return hash.digest('hex')
}

async function streamMultipartPush(targetUrl, { filePath, fileName, fileSize, fields, pairingToken = '' }) {
  const parsed = new URL(targetUrl)
  const client = parsed.protocol === 'https:' ? https : http
  const boundary = `----Team118MarsBoundary${randomUUID().replace(/-/g, '')}`
  const fieldParts = []
  for (const [key, value] of Object.entries(fields)) {
    if (value === undefined || value === null) continue
    fieldParts.push(
      Buffer.from(
        `--${boundary}\r\n` +
          `Content-Disposition: form-data; name="${key}"\r\n\r\n` +
          `${String(value)}\r\n`,
        'utf8'
      )
    )
  }
  const safeFileName = basename(fileName).replace(/["\r\n]/g, '_')
  const fileHeader = Buffer.from(
    `--${boundary}\r\n` +
      `Content-Disposition: form-data; name="file"; filename="${safeFileName}"\r\n` +
      'Content-Type: video/mp4\r\n\r\n',
    'utf8'
  )
  const footer = Buffer.from(`\r\n--${boundary}--\r\n`, 'utf8')
  const totalLength =
    fieldParts.reduce((sum, buf) => sum + buf.length, 0) +
    fileHeader.length +
    fileSize +
    footer.length

  const headers = {
    'Content-Type': `multipart/form-data; boundary=${boundary}`,
    'Content-Length': String(totalLength),
    Accept: 'application/json'
  }

  const cleanPairingToken = String(pairingToken || '').trim()
  if (cleanPairingToken) {
    // Pass 1: compute SHA-256 over the exact multipart bytes in O(1) RAM.
    const bodySha256 = await hashMultipartBody(fieldParts, fileHeader, filePath, fileSize, footer)
    const noncePayload = await httpGetJson(new URL('/api/pairing/nonce', parsed).toString(), 3000)
    const nonce = typeof noncePayload?.nonce === 'string' ? noncePayload.nonce.trim() : ''
    if (!isValidPairingHex(nonce)) {
      throw new Error('Cart Hub returned an invalid pairing nonce')
    }
    const challenge = randomBytes(16).toString('hex')
    const signature = computeRequestSig(
      cleanPairingToken,
      nonce,
      'POST',
      decodeURIComponent(parsed.pathname),
      parsed.search.replace(/^\?/, ''),
      bodySha256,
      challenge
    )
    if (!signature) {
      throw new Error('Unable to sign request for Cart Hub pairing')
    }
    headers[PAIRING_NONCE_HEADER] = nonce
    headers[PAIRING_CHALLENGE_HEADER] = challenge
    headers[PAIRING_BODY_SHA256_HEADER] = bodySha256
    headers[PAIRING_SIGNATURE_HEADER] = signature
  }

  // Pass 2: stream the identical multipart body over HTTP.
  const rawTimeout = Number(process.env.RECORDER_UPLOAD_TIMEOUT_MS)
  const uploadTimeoutMs = Number.isFinite(rawTimeout) && rawTimeout > 0 ? rawTimeout : 120_000
  return new Promise((resolveReq, rejectReq) => {
    let settled = false
    let responseRejected = false
    let fileStream = null
    let sizeGuard = null

    const cleanupStreams = () => {
      if (fileStream) {
        fileStream.unpipe()
        fileStream.destroy()
        fileStream = null
      }
      if (sizeGuard) {
        sizeGuard.unpipe()
        sizeGuard.destroy()
        sizeGuard = null
      }
    }

    const finishResolve = val => {
      if (settled) return
      settled = true
      cleanupStreams()
      resolveReq(val)
    }

    const finishReject = err => {
      if (settled) return
      settled = true
      cleanupStreams()
      rejectReq(err)
    }

    const req = client.request(
      parsed,
      {
        method: 'POST',
        headers
      },
      res => {
        if ((res.statusCode || 0) >= 400) {
          responseRejected = true
          cleanupStreams()
        }
        res.on('error', finishReject)
        const chunks = []
        res.on('data', chunk => chunks.push(chunk))
        res.on('end', () => {
          const text = Buffer.concat(chunks).toString('utf8')
          let json = null
          try {
            json = JSON.parse(text)
          } catch {
            json = null
          }
          finishResolve({ statusCode: res.statusCode || 0, json, text })
          if (responseRejected) req.destroy()
        })
      }
    )

    req.on('error', finishReject)
    req.setTimeout(uploadTimeoutMs, () => {
      const err = new Error('Upload timed out')
      fileStream?.destroy()
      sizeGuard?.destroy()
      req.destroy(err)
      finishReject(err)
    })

    let streamedBytes = 0
    sizeGuard = new Transform({
      transform(chunk, _enc, cb) {
        if (streamedBytes + chunk.length > fileSize) {
          cb(new Error(`File grew during upload: ${basename(filePath)}`))
          return
        }
        streamedBytes += chunk.length
        cb(null, chunk)
      },
      flush(cb) {
        if (streamedBytes !== fileSize) {
          cb(new Error(`File truncated during upload: ${basename(filePath)} (${streamedBytes} !== ${fileSize})`))
          return
        }
        cb()
      }
    })
    sizeGuard.on('error', err => {
      if (settled || responseRejected) return
      req.destroy(err)
      finishReject(err)
    })
    sizeGuard.on('end', () => {
      if (!settled && !responseRejected) {
        req.write(footer)
        req.end()
      }
    })

    fileStream = createReadStream(filePath)
    fileStream.on('error', err => {
      if (settled || responseRejected) return
      req.destroy(err)
      finishReject(err)
    })

    for (const buf of fieldParts) {
      req.write(buf)
    }
    req.write(fileHeader)
    fileStream.pipe(sizeGuard).pipe(req, { end: false })
  })
}

async function probeCartHealth() {
  if (!config.cartUrl) {
    cartStatus.configured = false
    cartStatus.connected = false
    cartStatus.pairingRequired = false
    cartStatus.activeEventCode = null
    cartStatus.activeEventYear = null
    cartStatus.activeMatchLabel = null
    cartStatus.activeMatchSource = null
    cartStatus.activeMatchReplay = null
    return false
  }
  cartStatus.configured = true
  try {
    const challenge = config.pairingToken ? randomBytes(16).toString('hex') : ''
    const healthUrl = challenge
      ? `${config.cartUrl}/api/health?challenge=${challenge}`
      : `${config.cartUrl}/api/health`
    const data = await httpGetJson(healthUrl, 1500)
    if (config.pairingToken) {
      const expectedProof = computeCartProof(config.pairingToken, challenge)
      if (!timingSafeHexEqual(data?.pairing_proof, expectedProof)) {
        cartStatus.connected = false
        cartStatus.activeEventCode = null
        cartStatus.activeEventYear = null
        cartStatus.activeMatchLabel = null
        cartStatus.activeMatchSource = null
        cartStatus.activeMatchReplay = null
        cartStatus.lastError = PAIRING_VERIFY_ERROR
        return false
      }
    }
    cartStatus.connected = data?.status === 'ok'
    cartStatus.pairingRequired = data?.pairing_required === true
    cartStatus.activeEventCode = typeof data?.active_event_code === 'string' ? data.active_event_code : null
    cartStatus.activeEventYear = Number.isSafeInteger(data?.active_event_year) ? data.active_event_year : null
    cartStatus.activeMatchLabel = typeof data?.active_match_label === 'string' ? data.active_match_label : null
    const hasMatchLabel = Boolean(cartStatus.activeMatchLabel && cartStatus.activeMatchLabel.trim())
    cartStatus.activeMatchSource = cartStatus.connected && hasMatchLabel && typeof data?.active_match_source === 'string' && data.active_match_source.trim()
      ? data.active_match_source.trim()
      : null
    cartStatus.activeMatchReplay = cartStatus.connected && hasMatchLabel && Number.isSafeInteger(data?.active_match_replay) && data.active_match_replay > 0
      ? data.active_match_replay
      : null
    if (!config.pairingToken && data?.pairing_required === true) {
      cartStatus.lastError = PAIRING_REQUIRED_ERROR
    } else if (
      cartStatus.connected &&
      !cartStatus.syncing &&
      (
        cartStatus.lastError === 'Cart Hub unreachable' ||
        cartStatus.lastError === PAIRING_VERIFY_ERROR ||
        cartStatus.lastError === PAIRING_REQUIRED_ERROR
      )
    ) {
      cartStatus.lastError = null
    }
    return cartStatus.connected
  } catch {
    cartStatus.connected = false
    cartStatus.pairingRequired = false
    cartStatus.activeEventCode = null
    cartStatus.activeEventYear = null
    cartStatus.activeMatchLabel = null
    cartStatus.activeMatchSource = null
    cartStatus.activeMatchReplay = null
    if (cartStatus.lastError === PAIRING_VERIFY_ERROR || cartStatus.lastError === PAIRING_REQUIRED_ERROR) {
      cartStatus.lastError = null
    }
    return false
  }
}

async function countPendingClips(clips) {
  let pendingCount = 0
  for (const clip of clips) {
    const sha = typeof clip.sidecar?.sha256 === 'string' ? clip.sidecar.sha256.toLowerCase() : null
    if (sha && syncedBySha[sha]) continue
    pendingCount++
  }
  return pendingCount
}

async function runCartSyncPass({ force = false } = {}) {
  if (!config.cartUrl) return getCartStatus()
  if (!force && !config.autoPushToCart) {
    await probeCartHealth()
    const clips = await listExportedClips()
    cartStatus.pendingCount = await countPendingClips(clips)
    return getCartStatus()
  }

  const online = await probeCartHealth()
  const clips = await listExportedClips()
  cartStatus.pendingCount = await countPendingClips(clips)
  if (!online) {
    if (force && cartStatus.lastError !== PAIRING_VERIFY_ERROR) {
      cartStatus.lastError = 'Cart Hub unreachable'
    }
    return getCartStatus()
  }
  if (!config.pairingToken && cartStatus.pairingRequired) {
    cartStatus.lastError = PAIRING_REQUIRED_ERROR
    return getCartStatus()
  }

  const unsynced = []
  for (const clip of clips) {
    const sidecarSha =
      typeof clip.sidecar?.sha256 === 'string' ? clip.sidecar.sha256.toLowerCase() : null
    if (sidecarSha && syncedBySha[sidecarSha]) continue
    unsynced.push(clip)
  }
  cartStatus.pendingCount = unsynced.length
  if (!unsynced.length) return getCartStatus()

  cartStatus.syncing = true
  try {
    for (const clip of unsynced) {
      const digestInfo =
        typeof clip.sidecar?.sha256 === 'string' &&
        /^[0-9a-f]{64}$/i.test(clip.sidecar.sha256) &&
        Number(clip.sidecar?.size_bytes) === clip.sizeBytes
          ? { sha256: clip.sidecar.sha256.toLowerCase(), size_bytes: clip.sizeBytes }
          : await hashFile(clip.filePath)

      if (syncedBySha[digestInfo.sha256]) {
        cartStatus.pendingCount = Math.max(0, cartStatus.pendingCount - 1)
        continue
      }

      const metadata = {
        ...(clip.sidecar && typeof clip.sidecar === 'object' ? clip.sidecar : {}),
        device_id: config.deviceId,
        sha256: digestInfo.sha256,
        size_bytes: digestInfo.size_bytes
      }

      const resp = await streamMultipartPush(`${config.cartUrl}/api/media/push`, {
        filePath: clip.filePath,
        fileName: clip.name,
        fileSize: digestInfo.size_bytes,
        pairingToken: config.pairingToken,
        fields: {
          device_id: config.deviceId,
          expected_sha256: digestInfo.sha256,
          metadata: JSON.stringify(metadata)
        }
      })

      if (resp.statusCode === 403) {
        const detail = resp.json?.detail || 'HTTP 403'
        throw new Error(`Cart Hub pairing rejected for ${clip.name}: ${detail}`)
      }
      if (resp.statusCode !== 200 || !resp.json) {
        const detail = resp.json?.detail || `HTTP ${resp.statusCode}`
        throw new Error(`Push rejected for ${clip.name}: ${detail}`)
      }
      const ackSha = String(resp.json.sha256 || '').toLowerCase()
      if (ackSha !== digestInfo.sha256) {
        throw new Error(`SHA-256 ACK mismatch for ${clip.name}`)
      }

      syncedBySha[digestInfo.sha256] = {
        name: clip.name,
        bundle_id: resp.json.bundle_id || null,
        display_name: resp.json.display_name || null,
        relative_path: resp.json.relative_path || null,
        synced_at_utc: new Date().toISOString()
      }
      await saveSyncState()
      cartStatus.lastSyncedClip = clip.name
      cartStatus.lastError = null
      cartStatus.pendingCount = Math.max(0, cartStatus.pendingCount - 1)
    }
  } catch (error) {
    cartStatus.lastError = error.message
  } finally {
    cartStatus.syncing = false
  }
  return getCartStatus()
}

function triggerCartSync({ force = false } = {}) {
  if (syncInFlight) {
    if (!force || syncInFlightForce) return syncInFlight
    return syncInFlight.then(() => triggerCartSync({ force: true }))
  }
  syncInFlightForce = force
  syncInFlight = runCartSyncPass({ force }).finally(() => {
    syncInFlight = null
    syncInFlightForce = false
  })
  return syncInFlight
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
  return groups.sort((a, b) =>
    a.location === b.location ? b.clips[0].localeCompare(a.clips[0]) : a.location === 'Match Footage' ? -1 : 1
  )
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

function parseEnvBytes(name, fallback) {
  const raw = process.env[name]
  if (raw === undefined || raw.trim() === '') return fallback
  const num = Number(raw)
  return Number.isFinite(num) && num >= 0 ? num : fallback
}

const GIB = 1024 ** 3
const MIB = 1024 ** 2
const RECORDER_MIN_START_BYTES = parseEnvBytes('RECORDER_MIN_START_BYTES', 2 * GIB)
const RECORDER_MIN_CHUNK_BYTES = parseEnvBytes('RECORDER_MIN_CHUNK_BYTES', 512 * MIB)
const RECORDER_MIN_PUBLISH_BYTES = parseEnvBytes('RECORDER_MIN_PUBLISH_BYTES', 2 * GIB)
const RECORDER_WARN_BYTES = 10 * GIB

let diskMetricsWarned = false
async function getDiskMetrics() {
  try {
    const info = await statfs(storage)
    const free_bytes = Math.max(0, Math.floor(Number(info.bavail) * Number(info.bsize)))
    const total_bytes = Math.max(0, Math.floor(Number(info.blocks) * Number(info.bsize)))
    return {
      free_bytes,
      total_bytes,
      free_gb: Number((free_bytes / GIB).toFixed(1)),
      total_gb: Number((total_bytes / GIB).toFixed(1)),
      low_warning: total_bytes > 0 && free_bytes < RECORDER_WARN_BYTES
    }
  } catch (error) {
    if (!diskMetricsWarned) {
      diskMetricsWarned = true
      console.warn('Unable to read disk metrics:', error?.message || error)
    }
    return null
  }
}

function isDiskFullError(error) {
  if (!error) return false
  if (error.code === 'ENOSPC') return true
  const text = `${error.stderr || ''}\n${error.message || ''}`
  return /no space left on device|enospc/i.test(text)
}

async function isDiskFullFailure(error) {
  if (isDiskFullError(error)) return true
  const metrics = await getDiskMetrics()
  return Boolean(metrics && metrics.free_bytes < RECORDER_MIN_CHUNK_BYTES)
}

async function checkDiskSpace(requiredBytes, message) {
  const metrics = await getDiskMetrics()
  if (metrics && metrics.free_bytes < requiredBytes) {
    throw fail(message, 507)
  }
}

const service = http.createServer(async (req, res) => {
  res.setHeader('Cache-Control', 'no-store')
  res.setHeader('X-Content-Type-Options', 'nosniff')
  try {
    const port = service.address().port
    if (!['127.0.0.1:' + port, 'localhost:' + port].includes(req.headers.host)) {
      throw fail('Local access only.', 403)
    }
    const url = new URL(req.url, 'http://' + req.headers.host)
    if (req.method === 'GET') {
      if (url.pathname === '/api/health') {
        return send(res, 200, {
          status: 'ok',
          service: 'field-recorder',
          version: appVersion,
          data_dir: storage,
          disk: await getDiskMetrics(),
          cart: getCartStatus()
        })
      }
      if (url.pathname === '/api/cart/status') return send(res, 200, getCartStatus())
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
    if (req.method !== 'POST' || req.headers.origin !== url.origin) {
      throw fail('Request must come from the local recorder.', 403)
    }
    if (url.pathname === '/api/cart/sync') {
      return send(res, 200, await triggerCartSync({ force: true }))
    }
    if (url.pathname === '/api/start') {
      await checkTools()
      const minStartGb = Number((RECORDER_MIN_START_BYTES / GIB).toFixed(1))
      await checkDiskSpace(
        RECORDER_MIN_START_BYTES,
        `Not enough free disk space on this tablet to start recording (need at least ${minStartGb} GB free).`
      )
      const id = randomUUID()
      const path = join(pending, id)
      await mkdir(path)
      const session = { id, path, started: new Date().toISOString(), capture: join(path, 'capture.webm'), bytes: 0 }
      try {
        await writeFile(session.capture, '')
      } catch (error) {
        await rm(path, { recursive: true, force: true }).catch(() => {})
        throw error
      }
      sessions.set(id, session)
      return send(res, 201, { id })
    }
    const session = await findSession(url.searchParams.get('id'))
    if (!session) throw fail('Recording session is unavailable. Check the Pending folder for captured footage.', 404)
    if (session.busy) throw fail('The recording is busy.', 409)
    session.busy = true
    try {
      if (url.pathname === '/api/chunk') {
        if (session.result || url.searchParams.get('offset') !== String(session.bytes)) {
          throw fail('Recording data is out of order.', 409)
        }
        const chunk = await body(req, 32 * 1024 * 1024)
        const lowChunkMsg = session.bytes > 0
          ? 'Disk space critically low on this tablet. Stopping capture — captured footage remains in Pending.'
          : 'Disk space critically low on this tablet. Recording stopped.'
        try {
          await checkDiskSpace(RECORDER_MIN_CHUNK_BYTES + chunk.length, lowChunkMsg)
        } catch (error) {
          if (error?.status === 507 && session.bytes === 0) {
            sessions.delete(session.id)
            await rm(session.path, { recursive: true, force: true }).catch(() => {})
          }
          throw error
        }
        await appendFile(session.capture, chunk).catch(async error => {
          await truncate(session.capture, session.bytes).catch(truncErr => {
            console.error('Failed to truncate partial chunk:', truncErr?.message || truncErr)
          })
          if (error?.code === 'ENOSPC') {
            if (session.bytes === 0) {
              sessions.delete(session.id)
              await rm(session.path, { recursive: true, force: true }).catch(() => {})
              throw fail('Disk is full on this tablet. Recording stopped.', 507)
            }
            throw fail('Disk is full on this tablet. Captured footage remains in Pending.', 507)
          }
          throw error
        })
        session.bytes += chunk.length
        return send(res, 200, { bytes: session.bytes })
      }
      if (url.pathname === '/api/publish') {
        if (session.result) return send(res, 200, session.result)
        if (!session.bytes) throw fail('No footage was captured.')
        const captureInfo = await stat(session.capture).catch(() => ({ size: session.bytes }))
        const needed = Math.max(RECORDER_MIN_PUBLISH_BYTES, captureInfo.size * 2)
        await checkDiskSpace(
          needed,
          'Not enough free disk space on this tablet to export this match. Captured footage remains in Pending.'
        )
        const form = JSON.parse(await body(req, 8 * 1024 * 1024))
        return send(res, 200, await publish(session, form))
      }
      throw fail('Page not found.', 404)
    } finally {
      session.busy = false
    }
  } catch (error) {
    if (error?.code === 'ENOSPC' && !error.status) {
      error.status = 507
      error.message = 'Disk is full. Captured footage remains in Pending. Free space and retry.'
    }
    if (!error.status) console.error(error.message)
    if (!res.headersSent) {
      send(res, error.status || 500, {
        error: error.status
          ? error.message
          : 'Unable to finish. Captured footage remains in Pending. Check the launcher window and retry.'
      })
    } else {
      res.destroy()
    }
  }
})

let pollTimer = null
function shutdown() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  service.close(() => process.exit(0))
  setTimeout(() => process.exit(0), 2000).unref()
}
process.on('SIGINT', shutdown)
process.on('SIGTERM', shutdown)

const listenPort = Object.hasOwn(process.env, 'RECORDER_PORT')
  ? Number(process.env.RECORDER_PORT)
  : Number(config.port ?? 1185)
service.listen(Number.isFinite(listenPort) ? listenPort : 1185, '127.0.0.1', () => {
  const url = 'http://127.0.0.1:' + service.address().port
  console.log('Robonauts Camera Recorder ' + url)
  if (config.cartUrl) {
    void triggerCartSync()
    pollTimer = setInterval(() => {
      void triggerCartSync()
    }, 3000)
    pollTimer.unref()
  }
  if (process.argv.includes('--open') && process.platform === 'win32') {
    spawn('rundll32.exe', ['url.dll,FileProtocolHandler', url], { stdio: 'ignore', windowsHide: true })
      .on('error', error => console.error(error.message))
  }
})
