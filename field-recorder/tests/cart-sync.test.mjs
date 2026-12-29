import http from 'node:http'
import { execFileSync, spawn } from 'node:child_process'
import { once } from 'node:events'
import { createHash, createHmac, randomBytes } from 'node:crypto'
import { existsSync } from 'node:fs'
import { chmod, mkdtemp, mkdir, readFile, rm, stat, truncate, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import assert from 'node:assert/strict'

const recorderScript = fileURLToPath(new URL('../recorder.mjs', import.meta.url))
const pkg = JSON.parse(await readFile(new URL('../package.json', import.meta.url), 'utf8'))

function sha256Hex(buf) {
  return createHash('sha256').update(buf).digest('hex')
}

function hasUsableWindowsTools() {
  const resolveTool = (envKey, binaryName) => {
    const override = process.env[envKey]
    if (override) return override
    for (const dir of [resolve(dirname(recorderScript), '..', 'bin'), 'C:\\Team118\\current\\bin', 'C:\\Team118\\bin']) {
      const candidate = join(dir, binaryName + '.exe')
      if (existsSync(candidate)) return candidate
    }
    return binaryName
  }
  const ffmpegBin = resolveTool('RECORDER_FFMPEG', 'ffmpeg')
  const ffprobeBin = resolveTool('RECORDER_FFPROBE', 'ffprobe')
  try {
    const encoders = execFileSync(ffmpegBin, ['-hide_banner', '-encoders'], {
      windowsHide: true,
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'ignore']
    })
    if (!/\blibx264\b/.test(encoders)) return false
    execFileSync(ffprobeBin, ['-version'], { windowsHide: true, stdio: 'ignore' })
    return true
  } catch {
    return false
  }
}

function parseMultipart(contentType, rawBody) {
  const match = /boundary=([^\s;]+)/i.exec(contentType || '')
  assert.ok(match, 'Expected multipart boundary')
  const boundary = Buffer.from(`--${match[1].replace(/^"|"$/g, '')}`)
  const parts = {}
  let pos = 0
  while (pos < rawBody.length) {
    const start = rawBody.indexOf(boundary, pos)
    if (start === -1) break
    let next = start + boundary.length
    if (rawBody.subarray(next, next + 2).toString() === '--') break
    if (rawBody.subarray(next, next + 2).toString() === '\r\n') next += 2
    const headerEnd = rawBody.indexOf(Buffer.from('\r\n\r\n'), next)
    assert.ok(headerEnd !== -1, 'Malformed multipart header')
    const headerText = rawBody.subarray(next, headerEnd).toString('utf8')
    const dataStart = headerEnd + 4
    const partEnd = rawBody.indexOf(boundary, dataStart)
    assert.ok(partEnd !== -1, 'Malformed multipart end')
    // Strip trailing CRLF before next boundary.
    const data = rawBody.subarray(dataStart, partEnd - 2)
    const nameMatch = /name="([^"]+)"/.exec(headerText)
    const fileMatch = /filename="([^"]+)"/.exec(headerText)
    if (nameMatch) {
      parts[nameMatch[1]] = fileMatch ? { filename: fileMatch[1], data } : data.toString('utf8')
    }
    pos = partEnd
  }
  return parts
}

async function startRecorder(dataDir, extraEnv = {}) {
  const child = spawn(process.execPath, [recorderScript], {
    env: { ...process.env, RECORDER_DATA: dataDir, RECORDER_PORT: '0', ...extraEnv },
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe']
  })
  let stderr = ''
  child.stderr.on('data', chunk => { stderr += chunk })
  const url = await new Promise((resolve, reject) => {
    let stdout = ''
    const timer = setTimeout(() => {
      child.kill()
      reject(new Error(`Recorder launch timed out. stderr=${stderr}`))
    }, 10000)
    child.once('exit', code => {
      clearTimeout(timer)
      reject(new Error(`Recorder exited early (${code}). stderr=${stderr}`))
    })
    child.once('error', error => {
      clearTimeout(timer)
      reject(error)
    })
    child.stdout.on('data', chunk => {
      stdout += chunk
      const found = stdout.match(/http:\/\/127\.0\.0\.1:\d+/)
      if (found) {
        clearTimeout(timer)
        resolve(found[0])
      }
    })
  })
  return { child, url }
}

async function stopProcess(child) {
  if (!child || child.exitCode !== null || child.signalCode !== null) return
  const exited = once(child, 'exit')
  child.kill()
  await exited
}

function rawGetWithHost(urlStr, hostHeader) {
  const parsed = new URL(urlStr)
  return new Promise((resolve, reject) => {
    const req = http.request(
      { hostname: parsed.hostname, port: parsed.port, path: parsed.pathname, method: 'GET', headers: { Host: hostHeader } },
      res => {
        const chunks = []
        res.on('data', c => chunks.push(c))
        res.on('end', () => resolve({ status: res.statusCode, text: Buffer.concat(chunks).toString('utf8') }))
      }
    )
    req.on('error', reject)
    req.end()
  })
}

async function writeClip(dataDir, eventFolder, fileName, payload, sidecarOverrides = {}) {
  const dir = join(dataDir, 'Match Footage', eventFolder)
  await mkdir(dir, { recursive: true })
  const filePath = join(dir, fileName)
  const buf = Buffer.from(payload)
  const sha = sha256Hex(buf)
  await writeFile(filePath, buf)
  const stem = fileName.replace(/\.mp4$/i, '')
  const sidecar = {
    schema_version: 1,
    event_code: 'TXHOU',
    event_display_name: 'Houston District',
    season_year: 2026,
    match_label: 'Q17',
    match_type: 'Q',
    match_number: 17,
    camera_view: 'Field-side',
    view_slug: 'field-side',
    recorded_at_utc: '2026-04-04T15:00:00.000Z',
    duration_seconds: 142.5,
    title_card_seconds: 1.0,
    has_audio: true,
    sha256: sha,
    size_bytes: buf.length,
    source_app: 'mars-field-recorder',
    source_version: pkg.version,
    location: 'Match Footage',
    ...sidecarOverrides
  }
  await writeFile(join(dir, `${stem}.match.json`), JSON.stringify(sidecar, null, 2), 'utf8')
  return { filePath, sha, size: buf.length }
}

async function getUnusedPort() {
  const srv = http.createServer()
  await new Promise(resolve => srv.listen(0, '127.0.0.1', resolve))
  const { port } = srv.address()
  await new Promise(resolve => srv.close(resolve))
  return port
}

const tempRoot = await mkdtemp(join(tmpdir(), 'mars-field-recorder-sync-'))
let mockMode = 'bad_ack'
let mockHealthStatus = 200
let mockHealthOverrides = {}
const pushRequests = []

const mockCart = http.createServer(async (req, res) => {
  if (req.method === 'GET' && req.url === '/api/health') {
    if (mockHealthStatus !== 200) {
      res.writeHead(mockHealthStatus, { 'Content-Type': 'application/json' }).end(JSON.stringify({ detail: 'error' }))
      return
    }
    res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({
      status: 'ok',
      active_event_code: 'TXHOU',
      active_event_year: 2026,
      active_match_label: 'Q17',
      media_push_supported: true,
      ...mockHealthOverrides
    }))
    return
  }
  if (req.method === 'POST' && req.url === '/api/media/push') {
    const chunks = []
    for await (const chunk of req) chunks.push(chunk)
    const raw = Buffer.concat(chunks)
    assert.ok(Number(req.headers['content-length']) > 0, 'Expected explicit Content-Length on streaming push')
    const parts = parseMultipart(req.headers['content-type'], raw)
    const actualSha = sha256Hex(parts.file.data)
    const metadata = JSON.parse(parts.metadata)
    pushRequests.push({
      device_id: parts.device_id,
      expected_sha256: parts.expected_sha256,
      filename: parts.file.filename,
      metadata,
      actualSha,
      bytes: parts.file.data.length
    })
    if (mockMode === 'bad_ack') {
      res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({
        status: 'ingested',
        deduplicated: false,
        sha256: '0'.repeat(64)
      }))
      return
    }
    const isDuplicate = mockMode === 'duplicate'
    res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({
      status: isDuplicate ? 'duplicate' : 'ingested',
      deduplicated: isDuplicate,
      sha256: actualSha,
      bundle_id: '2026_TXHOU_Q17',
      display_name: 'Q17',
      relative_path: `video/${parts.file.filename}`
    }))
    return
  }
  res.writeHead(404).end('not found')
})

let recorder = null
let offlineRecorder = null

try {
  await new Promise(resolve => mockCart.listen(0, '127.0.0.1', resolve))
  const mockUrl = `http://127.0.0.1:${mockCart.address().port}`

  const dataDir = join(tempRoot, 'online')
  const clip1 = await writeClip(dataDir, '2026_TXHOU', '20260404_150000_TXHOU_Q17_field-side_11111111.mp4', 'fake-mp4-clip-1-bytes')

  recorder = await startRecorder(dataDir, {
    RECORDER_CART_URL: mockUrl,
    RECORDER_DEVICE_ID: 'field-rig-test'
  })

  // Security checks: Host header and Origin enforcement
  const badHost = await rawGetWithHost(`${recorder.url}/api/health`, 'evil.example:1185')
  assert.equal(badHost.status, 403)
  const badOrigin = await fetch(`${recorder.url}/api/cart/sync`, {
    method: 'POST',
    headers: { Origin: 'http://evil.example' }
  })
  assert.equal(badOrigin.status, 403)

  // Health & version alignment
  const health = await (await fetch(`${recorder.url}/api/health`)).json()
  assert.equal(health.status, 'ok')
  assert.equal(health.service, 'field-recorder')
  assert.equal(health.version, pkg.version)
  assert.equal(health.cart.configured, true)

  // Trigger sync while mock Cart returns a mismatched SHA-256 ACK
  const badSync = await (await fetch(`${recorder.url}/api/cart/sync`, {
    method: 'POST',
    headers: { Origin: recorder.url }
  })).json()
  assert.equal(badSync.connected, true)
  assert.equal(badSync.activeEventCode, 'TXHOU')
  assert.equal(badSync.activeEventYear, 2026)
  assert.equal(badSync.activeMatchLabel, 'Q17')
  assert.equal(badSync.activeMatchSource, null)
  assert.equal(badSync.activeMatchReplay, null)
  assert.equal(badSync.pendingCount, 1)
  assert.equal(badSync.syncedCount, 0)
  assert.match(String(badSync.lastError || ''), /SHA-256 ACK mismatch/)

  // Now switch mock Cart to valid ACK and sync again
  mockMode = 'ok'
  const okSync = await (await fetch(`${recorder.url}/api/cart/sync`, {
    method: 'POST',
    headers: { Origin: recorder.url }
  })).json()
  assert.equal(okSync.lastError, null)
  assert.equal(okSync.pendingCount, 0)
  assert.equal(okSync.syncedCount, 1)
  assert.equal(okSync.lastSyncedClip, '20260404_150000_TXHOU_Q17_field-side_11111111.mp4')

  const lastPush = pushRequests.at(-1)
  assert.equal(lastPush.device_id, 'field-rig-test')
  assert.equal(lastPush.expected_sha256, clip1.sha)
  assert.equal(lastPush.actualSha, clip1.sha)
  assert.equal(lastPush.bytes, clip1.size)
  assert.equal(lastPush.metadata.camera_view, 'Field-side')
  assert.equal(lastPush.metadata.title_card_seconds, 1.0)

  const stateRaw = JSON.parse(await readFile(join(dataDir, '.cart-sync-state.json'), 'utf8'))
  assert.equal(stateRaw.synced[clip1.sha].bundle_id, '2026_TXHOU_Q17')

  // Repeat sync does not re-upload already synced clip
  const countAfterClip1 = pushRequests.length
  const noopSync = await (await fetch(`${recorder.url}/api/cart/sync`, {
    method: 'POST',
    headers: { Origin: recorder.url }
  })).json()
  assert.equal(noopSync.pendingCount, 0)
  assert.equal(pushRequests.length, countAfterClip1)

  // Duplicate ACK from Cart Hub still marks clip synced locally
  mockMode = 'duplicate'
  const clip2 = await writeClip(
    dataDir,
    '2026_TXHOU',
    '20260404_151000_TXHOU_Q18_full-field_22222222.mp4',
    'fake-mp4-clip-2-bytes',
    { match_label: 'Q18', match_number: 18, camera_view: 'Full field', view_slug: 'full-field' }
  )
  const dupSync = await (await fetch(`${recorder.url}/api/cart/sync`, {
    method: 'POST',
    headers: { Origin: recorder.url }
  })).json()
  assert.equal(dupSync.lastError, null)
  assert.equal(dupSync.pendingCount, 0)
  assert.equal(dupSync.syncedCount, 2)
  assert.equal(pushRequests.length, countAfterClip1 + 1)
  assert.equal(pushRequests.at(-1).expected_sha256, clip2.sha)

  // Optional active_match_source / active_match_replay parsing and resets
  mockHealthOverrides = { active_match_source: 'ds_fms', active_match_replay: 2 }
  const metaSync = await (await fetch(`${recorder.url}/api/cart/sync`, {
    method: 'POST',
    headers: { Origin: recorder.url }
  })).json()
  assert.equal(metaSync.connected, true)
  assert.equal(metaSync.activeMatchSource, 'ds_fms')
  assert.equal(metaSync.activeMatchReplay, 2)

  // Trimmed / case-preserved source values pass through cleanly
  mockHealthOverrides = { active_match_source: '  ds_fms  ', active_match_replay: 1 }
  const trimmedSync = await (await fetch(`${recorder.url}/api/cart/sync`, {
    method: 'POST',
    headers: { Origin: recorder.url }
  })).json()
  assert.equal(trimmedSync.activeMatchSource, 'ds_fms')
  assert.equal(trimmedSync.activeMatchReplay, 1)

  mockHealthOverrides = { active_match_source: '  DS_FMS  ', active_match_replay: 1 }
  const upperSync = await (await fetch(`${recorder.url}/api/cart/sync`, {
    method: 'POST',
    headers: { Origin: recorder.url }
  })).json()
  assert.equal(upperSync.activeMatchSource, 'DS_FMS')
  assert.equal(upperSync.activeMatchReplay, 1)

  // Empty/whitespace active_match_label clears activeMatchSource and activeMatchReplay
  for (const emptyLabel of ['', '   ', null]) {
    mockHealthOverrides = { active_match_label: emptyLabel, active_match_source: 'ds_fms', active_match_replay: 2 }
    const emptyLabelSync = await (await fetch(`${recorder.url}/api/cart/sync`, {
      method: 'POST',
      headers: { Origin: recorder.url }
    })).json()
    assert.equal(emptyLabelSync.connected, true)
    assert.equal(emptyLabelSync.activeMatchSource, null)
    assert.equal(emptyLabelSync.activeMatchReplay, null)
  }

  // Invalid / non-positive / blank / unsafe integer values normalize to null
  for (const invalid of [
    { active_match_source: '   ', active_match_replay: 0 },
    { active_match_source: 42, active_match_replay: -1 },
    { active_match_source: null, active_match_replay: 1.5 },
    { active_match_source: '', active_match_replay: '1' },
    { active_event_year: 1e30, active_match_source: '', active_match_replay: 1e30 }
  ]) {
    mockHealthOverrides = invalid
    const invalidSync = await (await fetch(`${recorder.url}/api/cart/sync`, {
      method: 'POST',
      headers: { Origin: recorder.url }
    })).json()
    assert.equal(invalidSync.connected, true)
    if ('active_event_year' in invalid) assert.equal(invalidSync.activeEventYear, null)
    assert.equal(invalidSync.activeMatchSource, null)
    assert.equal(invalidSync.activeMatchReplay, null)
  }

  // Non-ok status (disconnected HTTP 200) resets both fields to null
  mockHealthOverrides = { status: 'degraded', active_match_source: 'ds_fms', active_match_replay: 1 }
  const degradedSync = await (await fetch(`${recorder.url}/api/cart/sync`, {
    method: 'POST',
    headers: { Origin: recorder.url }
  })).json()
  assert.equal(degradedSync.connected, false)
  assert.equal(degradedSync.activeMatchSource, null)
  assert.equal(degradedSync.activeMatchReplay, null)

  // Restore valid metadata, then confirm HTTP 500 resets both fields to null
  mockHealthOverrides = { active_match_source: 'ds_fms', active_match_replay: 1 }
  const restoredSync = await (await fetch(`${recorder.url}/api/cart/sync`, {
    method: 'POST',
    headers: { Origin: recorder.url }
  })).json()
  assert.equal(restoredSync.activeMatchSource, 'ds_fms')
  assert.equal(restoredSync.activeMatchReplay, 1)

  mockHealthStatus = 500
  const errSync = await (await fetch(`${recorder.url}/api/cart/sync`, {
    method: 'POST',
    headers: { Origin: recorder.url }
  })).json()
  assert.equal(errSync.connected, false)
  assert.equal(errSync.activeMatchSource, null)
  assert.equal(errSync.activeMatchReplay, null)
  mockHealthStatus = 200
  mockHealthOverrides = {}

  // Offline resilience when Cart Hub is unreachable
  const deadPort = await getUnusedPort()
  const offlineDir = join(tempRoot, 'offline')
  await writeClip(offlineDir, '2026_TXHOU', '20260404_152000_TXHOU_Q19_field-side_33333333.mp4', 'offline-clip-bytes', {
    match_label: 'Q19',
    match_number: 19
  })
  offlineRecorder = await startRecorder(offlineDir, {
    RECORDER_CART_URL: `http://127.0.0.1:${deadPort}`
  })
  const offlineHealth = await (await fetch(`${offlineRecorder.url}/api/health`)).json()
  assert.equal(offlineHealth.status, 'ok')
  assert.equal(offlineHealth.cart.connected, false)

  const offlineSync = await (await fetch(`${offlineRecorder.url}/api/cart/sync`, {
    method: 'POST',
    headers: { Origin: offlineRecorder.url }
  })).json()
  assert.equal(offlineSync.connected, false)
  assert.equal(offlineSync.pendingCount, 1)
  assert.equal(offlineSync.syncedCount, 0)
  assert.equal(offlineSync.lastError, 'Cart Hub unreachable')
  assert.equal(offlineSync.activeMatchSource, null)
  assert.equal(offlineSync.activeMatchReplay, null)

  // Config file dataDir and port are respected when env overrides are absent
  const cfgPort = await getUnusedPort()
  const cfgDataDir = join(tempRoot, 'cfg-data')
  const cfgFilePath = join(tempRoot, 'field-recorder-config.json')
  await writeFile(cfgFilePath, JSON.stringify({
    cartUrl: '',
    deviceId: 'cfg-test-rig',
    dataDir: cfgDataDir,
    port: cfgPort
  }), 'utf8')
  const cfgEnv = { ...process.env, RECORDER_CONFIG: cfgFilePath }
  delete cfgEnv.RECORDER_DATA
  delete cfgEnv.RECORDER_PORT
  const cfgChild = spawn(process.execPath, [recorderScript], {
    env: cfgEnv,
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe']
  })
  try {
    const cfgUrl = await new Promise((resolve, reject) => {
      let stdout = ''
      let stderr = ''
      const timer = setTimeout(() => {
        cfgChild.kill()
        reject(new Error(`Config-driven recorder timed out. stderr=${stderr}`))
      }, 10000)
      cfgChild.stderr.on('data', c => { stderr += c })
      cfgChild.once('exit', code => {
        clearTimeout(timer)
        reject(new Error(`Config-driven recorder exited early (${code}). stderr=${stderr}`))
      })
      cfgChild.stdout.on('data', c => {
        stdout += c
        const found = stdout.match(/http:\/\/127\.0\.0\.1:\d+/)
        if (found) {
          clearTimeout(timer)
          resolve(found[0])
        }
      })
    })
    assert.equal(cfgUrl, `http://127.0.0.1:${cfgPort}`)
    const cfgHealth = await (await fetch(`${cfgUrl}/api/health`)).json()
    assert.equal(cfgHealth.status, 'ok')
    assert.equal(cfgHealth.data_dir, cfgDataDir)
    assert.equal(typeof cfgHealth.disk?.free_bytes, 'number')
    assert.equal(typeof cfgHealth.disk?.total_bytes, 'number')
    assert.equal(typeof cfgHealth.disk?.free_gb, 'number')
    assert.equal(cfgHealth.cart.activeMatchSource, null)
    assert.equal(cfgHealth.cart.activeMatchReplay, null)
    assert.equal(typeof cfgHealth.disk?.low_warning, 'boolean')
  } finally {
    await stopProcess(cfgChild)
  }

  // Verify HTTP 507 guards on /api/start, /api/chunk, /api/publish, and FFmpeg ENOSPC (no real ffmpeg needed on CI).
  const fakeToolEnv = {}
  let hasDiskGuardTools = false
  if (process.platform !== 'win32') {
    const fakeBinDir = join(tempRoot, 'fake-bin')
    await mkdir(fakeBinDir, { recursive: true })
    const fakeFfmpeg = join(fakeBinDir, 'ffmpeg')
    const fakeFfprobe = join(fakeBinDir, 'ffprobe')
    await writeFile(
      fakeFfmpeg,
      [
        '#!/bin/sh',
        'case "$*" in',
        '  *-encoders*) printf " V..... libx264\\n"; exit 0 ;;',
        '  *-filters*) exit 0 ;;',
        'esac',
        'if [ "$FAKE_FFMPEG_ENOSPC" = "1" ]; then',
        '  echo "Error writing trailer: No space left on device" >&2',
        '  exit 1',
        'fi',
        'exit 0',
        ''
      ].join('\n'),
      'utf8'
    )
    await writeFile(
      fakeFfprobe,
      [
        '#!/bin/sh',
        'case "$*" in',
        '  *-version*) printf "ffprobe version fake\\n"; exit 0 ;;',
        '  *"csv=p=0"*) printf "0.000,0.033\\n5.000,0.033\\n"; exit 0 ;;',
        '  *"-of json"*) printf \'{"streams":[{"codec_type":"video","width":1920,"height":1080,"r_frame_rate":"30/1","avg_frame_rate":"30/1"}]}\\n\'; exit 0 ;;',
        'esac',
        'exit 0',
        ''
      ].join('\n'),
      'utf8'
    )
    await chmod(fakeFfmpeg, 0o755)
    await chmod(fakeFfprobe, 0o755)
    fakeToolEnv.RECORDER_FFMPEG = fakeFfmpeg
    fakeToolEnv.RECORDER_FFPROBE = fakeFfprobe
    hasDiskGuardTools = true
  } else {
    hasDiskGuardTools = hasUsableWindowsTools()
  }

  const hugeThreshold = '999999999999999'
  if (hasDiskGuardTools) {
    const lowStartData = join(tempRoot, 'low-start')
    await mkdir(lowStartData, { recursive: true })
    const lowStart = await startRecorder(lowStartData, { ...fakeToolEnv, RECORDER_MIN_START_BYTES: hugeThreshold })
    try {
      const startRes = await fetch(`${lowStart.url}/api/start`, {
        method: 'POST',
        headers: { Origin: lowStart.url }
      })
      assert.equal(startRes.status, 507)
      const startJson = await startRes.json()
      assert.match(startJson.error, /tablet/i)
    } finally {
      await stopProcess(lowStart.child)
    }

    const lowChunkData = join(tempRoot, 'low-chunk')
    await mkdir(lowChunkData, { recursive: true })
    const lowChunk = await startRecorder(lowChunkData, { ...fakeToolEnv, RECORDER_MIN_CHUNK_BYTES: hugeThreshold })
    try {
      const startRes = await fetch(`${lowChunk.url}/api/start`, {
        method: 'POST',
        headers: { Origin: lowChunk.url }
      })
      assert.equal(startRes.status, 201)
      const { id } = await startRes.json()
      const chunkRes = await fetch(`${lowChunk.url}/api/chunk?id=${encodeURIComponent(id)}&offset=0`, {
        method: 'POST',
        headers: { Origin: lowChunk.url },
        body: Buffer.from('partial-webm-bytes')
      })
      assert.equal(chunkRes.status, 507)
      const chunkJson = await chunkRes.json()
      assert.ok(!/pending/i.test(chunkJson.error), `chunk-0 507 should not mention Pending: ${chunkJson.error}`)
      await assert.rejects(() => stat(join(lowChunkData, 'Pending', id)), { code: 'ENOENT' })
      const pendRes = await (await fetch(`${lowChunk.url}/api/pending?id=${encodeURIComponent(id)}`)).json()
      assert.equal(pendRes.available, false)
    } finally {
      await stopProcess(lowChunk.child)
    }

    const lowPubData = join(tempRoot, 'low-publish')
    await mkdir(lowPubData, { recursive: true })
    const lowPub = await startRecorder(lowPubData, {
      ...fakeToolEnv,
      RECORDER_MIN_START_BYTES: '0',
      RECORDER_MIN_CHUNK_BYTES: '0',
      RECORDER_MIN_PUBLISH_BYTES: hugeThreshold
    })
    try {
      const startRes = await fetch(`${lowPub.url}/api/start`, {
        method: 'POST',
        headers: { Origin: lowPub.url }
      })
      assert.equal(startRes.status, 201)
      const { id } = await startRes.json()
      const chunkRes = await fetch(`${lowPub.url}/api/chunk?id=${encodeURIComponent(id)}&offset=0`, {
        method: 'POST',
        headers: { Origin: lowPub.url },
        body: Buffer.from('captured-match-bytes')
      })
      assert.equal(chunkRes.status, 200)
      const pubRes = await fetch(`${lowPub.url}/api/publish?id=${encodeURIComponent(id)}`, {
        method: 'POST',
        headers: { Origin: lowPub.url, 'Content-Type': 'application/json' },
        body: JSON.stringify({ event: 'Houston', match: 'Q1', view: 'Field-side' })
      })
      assert.equal(pubRes.status, 507)
      const savedCapture = await readFile(join(lowPubData, 'Pending', id, 'capture.webm'))
      assert.equal(savedCapture.toString('utf8'), 'captured-match-bytes')
    } finally {
      await stopProcess(lowPub.child)
    }
  } else {
    const noToolsData = join(tempRoot, 'no-tools')
    await mkdir(noToolsData, { recursive: true })
    const noTools = await startRecorder(noToolsData, { RECORDER_MIN_START_BYTES: hugeThreshold })
    try {
      const startRes = await fetch(`${noTools.url}/api/start`, {
        method: 'POST',
        headers: { Origin: noTools.url }
      })
      assert.equal(startRes.status, 503)
      const json = await startRes.json()
      assert.match(json.error, /FFmpeg/i)
    } finally {
      await stopProcess(noTools.child)
    }
    console.log('Note: ffmpeg/ffprobe not installed on win32; verified /api/start 503 missing-tools guard and skipped /api/start 507 disk-guard subtests.')
  }

  if (process.platform !== 'win32') {
    const enospcPubData = join(tempRoot, 'ffmpeg-enospc')
    await mkdir(enospcPubData, { recursive: true })
    const enospcPub = await startRecorder(enospcPubData, {
      ...fakeToolEnv,
      FAKE_FFMPEG_ENOSPC: '1',
      RECORDER_MIN_START_BYTES: '0',
      RECORDER_MIN_CHUNK_BYTES: '0',
      RECORDER_MIN_PUBLISH_BYTES: '0'
    })
    try {
      const startRes = await fetch(`${enospcPub.url}/api/start`, {
        method: 'POST',
        headers: { Origin: enospcPub.url }
      })
      assert.equal(startRes.status, 201)
      const { id } = await startRes.json()
      const chunkRes = await fetch(`${enospcPub.url}/api/chunk?id=${encodeURIComponent(id)}&offset=0`, {
        method: 'POST',
        headers: { Origin: enospcPub.url },
        body: Buffer.from('captured-match-bytes')
      })
      assert.equal(chunkRes.status, 200)
      const pubRes = await fetch(`${enospcPub.url}/api/publish?id=${encodeURIComponent(id)}`, {
        method: 'POST',
        headers: { Origin: enospcPub.url, 'Content-Type': 'application/json' },
        body: JSON.stringify({ event: 'Houston', match: 'Q1', view: 'Field-side' })
      })
      assert.equal(pubRes.status, 507)
      const pubJson = await pubRes.json()
      assert.match(pubJson.error, /disk is full/i)
      const savedCapture = await readFile(join(enospcPubData, 'Pending', id, 'capture.webm'))
      assert.equal(savedCapture.toString('utf8'), 'captured-match-bytes')
    } finally {
      await stopProcess(enospcPub.child)
    }
  }

  // Verify app.js keeps captured draft on failure, stops queued uploads, and avoids duplicate Pending text.
  const appJs = await readFile(fileURLToPath(new URL('../recorder/app.js', import.meta.url)), 'utf8')
  assert.ok(appJs.includes('if (session.bytes) {'))
  assert.ok(!appJs.includes('if (session.bytes && !session.failure)'))
  assert.ok(appJs.includes('if (session.failure) return'))
  assert.ok(appJs.includes('!/pending/i.test('))

  // Pairing auth: paired Cart mock, rogue Cart mock, pairing_required warning, 403 rejection, and token non-disclosure.
  const pairingToken = 'test-pair-token-118-secret-value'
  const hmacSha256Hex = (token, message) =>
    createHmac('sha256', Buffer.from(token, 'utf8')).update(message, 'utf8').digest('hex')

  const issuedNonces = new Set()
  const spentNonces = new Set()
  let pairedHealthChallenges = 0
  let pairedNonceRequests = 0
  let pairedPushCount = 0
  let pairedMode = 'ok'
  let pairedPushAttempts = 0
  const pairedBodyShaHeaders = []
  let truncateTarget = null
  const pairedCart = http.createServer(async (req, res) => {
    const reqUrl = new URL(req.url, 'http://127.0.0.1')
    if (req.method === 'GET' && reqUrl.pathname === '/api/health') {
      const challenge = reqUrl.searchParams.get('challenge') || ''
      const payload = {
        status: 'ok',
        active_event_code: 'TXHOU',
        active_event_year: 2026,
        active_match_label: 'Q21',
        media_push_supported: true,
        pairing_required: true
      }
      if (/^[0-9a-f]{32,128}$/.test(challenge)) {
        pairedHealthChallenges++
        payload.pairing_proof = hmacSha256Hex(pairingToken, `team118-cart-proof-v2\n${challenge}`)
      }
      res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify(payload))
      return
    }
    if (req.method === 'GET' && reqUrl.pathname === '/api/pairing/nonce') {
      pairedNonceRequests++
      if (pairedMode === 'truncate_on_nonce' && truncateTarget) {
        await truncate(truncateTarget.path, truncateTarget.size - 2)
        truncateTarget = null
      }
      const nonce = randomBytes(32).toString('hex')
      issuedNonces.add(nonce)
      res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({ nonce }))
      return
    }
    if (req.method === 'POST' && reqUrl.pathname === '/api/media/push') {
      pairedPushAttempts++
      if (pairedMode === 'reject_403_early') {
        req.on('error', () => {})
        res.writeHead(403, { 'Content-Type': 'application/json' }).end(JSON.stringify({ detail: 'Nonce rejected' }))
        req.resume()
        return
      }
      const chunks = []
      try {
        for await (const chunk of req) chunks.push(chunk)
      } catch {
        return
      }
      const raw = Buffer.concat(chunks)
      const nonce = String(req.headers['x-team118-pair-nonce'] || '')
      const challenge = String(req.headers['x-team118-pair-challenge'] || '')
      const bodyShaHeader = String(req.headers['x-team118-pair-body-sha256'] || '')
      const signature = String(req.headers['x-team118-pair-signature'] || '')
      const bodySha = sha256Hex(raw)
      pairedBodyShaHeaders.push({ header: bodyShaHeader, actual: bodySha })
      const expectedSig = hmacSha256Hex(
        pairingToken,
        `team118-pit-request-v2\n${nonce}\nPOST\n${decodeURIComponent(reqUrl.pathname)}\n${reqUrl.search.replace(/^\?/, '')}\n${bodySha}\n${challenge}`
      )
      if (
        !issuedNonces.has(nonce) ||
        spentNonces.has(nonce) ||
        !/^[0-9a-f]{32,128}$/.test(challenge) ||
        bodyShaHeader !== bodySha ||
        signature !== expectedSig
      ) {
        res.writeHead(403, { 'Content-Type': 'application/json' }).end(JSON.stringify({ detail: 'Invalid pairing signature' }))
        return
      }
      spentNonces.add(nonce)
      pairedPushCount++
      const parts = parseMultipart(req.headers['content-type'], raw)
      const actualSha = sha256Hex(parts.file.data)
      res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({
        status: 'ingested',
        deduplicated: false,
        sha256: actualSha,
        bundle_id: '2026_TXHOU_Q21',
        display_name: 'Q21',
        relative_path: `video/${parts.file.filename}`
      }))
      return
    }
    res.writeHead(404).end('not found')
  })

  let roguePushCount = 0
  let rogueHealthCount = 0
  const rogueCart = http.createServer(async (req, res) => {
    const reqUrl = new URL(req.url, 'http://127.0.0.1')
    if (req.method === 'GET' && reqUrl.pathname === '/api/health') {
      rogueHealthCount++
      res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({
        status: 'ok',
        active_event_code: 'ROGUE',
        active_event_year: 2099,
        active_match_label: 'Q99',
        active_match_source: 'ds_fms',
        active_match_replay: 3,
        pairing_required: true,
        pairing_proof: 'f'.repeat(64)
      }))
      return
    }
    if (req.method === 'POST' && reqUrl.pathname === '/api/media/push') {
      roguePushCount++
    }
    res.writeHead(403, { 'Content-Type': 'application/json' }).end(JSON.stringify({ detail: 'Forbidden' }))
  })

  let pairedRecorder = null
  let rogueRecorder = null
  let unpairedRecorder = null
  let rejectRecorder = null
  let truncRecorder = null
  try {
    await new Promise(resolve => pairedCart.listen(0, '127.0.0.1', resolve))
    await new Promise(resolve => rogueCart.listen(0, '127.0.0.1', resolve))
    const pairedUrl = `http://127.0.0.1:${pairedCart.address().port}`
    const rogueUrl = `http://127.0.0.1:${rogueCart.address().port}`

    const pairedDir = join(tempRoot, 'paired')
    await writeClip(pairedDir, '2026_TXHOU', '20260404_153000_TXHOU_Q21_field-side_44444444.mp4', 'paired-mp4-clip-bytes', {
      match_label: 'Q21',
      match_number: 21
    })
    pairedRecorder = await startRecorder(pairedDir, {
      RECORDER_CART_URL: pairedUrl,
      RECORDER_PAIRING_TOKEN: `  ${pairingToken}  `
    })
    const pairedSync = await (await fetch(`${pairedRecorder.url}/api/cart/sync`, {
      method: 'POST',
      headers: { Origin: pairedRecorder.url }
    })).json()
    assert.equal(pairedSync.connected, true)
    assert.equal(pairedSync.pairingRequired, true)
    assert.equal(pairedSync.activeEventCode, 'TXHOU')
    assert.equal(pairedSync.activeEventYear, 2026)
    assert.equal(pairedSync.activeMatchLabel, 'Q21')
    assert.equal(pairedSync.lastError, null)
    assert.equal(pairedSync.pendingCount, 0)
    assert.equal(pairedSync.syncedCount, 1)
    assert.ok(pairedHealthChallenges >= 1, 'Expected /api/health?challenge=... call')
    assert.ok(pairedNonceRequests >= 1, 'Expected /api/pairing/nonce call')
    assert.equal(pairedPushCount, 1)
    assert.equal(pairedBodyShaHeaders.length, 1)
    assert.equal(pairedBodyShaHeaders[0].header, pairedBodyShaHeaders[0].actual)

    const pairedHealthText = await (await fetch(`${pairedRecorder.url}/api/health`)).text()
    const pairedStatusText = await (await fetch(`${pairedRecorder.url}/api/cart/status`)).text()
    assert.ok(!pairedHealthText.includes(pairingToken), 'pairingToken leaked in /api/health')
    assert.ok(!pairedHealthText.includes('pairingToken'), 'pairingToken key leaked in /api/health')
    assert.ok(!pairedStatusText.includes(pairingToken), 'pairingToken leaked in /api/cart/status')
    assert.ok(!pairedStatusText.includes('pairingToken'), 'pairingToken key leaked in /api/cart/status')

    const rogueDir = join(tempRoot, 'rogue')
    await writeClip(rogueDir, '2026_TXHOU', '20260404_154000_TXHOU_Q22_field-side_55555555.mp4', 'rogue-mp4-clip-bytes', {
      match_label: 'Q22',
      match_number: 22
    })
    rogueRecorder = await startRecorder(rogueDir, {
      RECORDER_CART_URL: rogueUrl,
      RECORDER_PAIRING_TOKEN: pairingToken
    })
    const rogueSync = await (await fetch(`${rogueRecorder.url}/api/cart/sync`, {
      method: 'POST',
      headers: { Origin: rogueRecorder.url }
    })).json()
    assert.ok(rogueHealthCount >= 1, 'Expected rogue /api/health probe')
    assert.equal(rogueSync.connected, false)
    assert.equal(rogueSync.activeEventCode, null)
    assert.equal(rogueSync.activeEventYear, null)
    assert.equal(rogueSync.activeMatchLabel, null)
    assert.equal(rogueSync.activeMatchSource, null)
    assert.equal(rogueSync.activeMatchReplay, null)
    assert.equal(rogueSync.pendingCount, 1)
    assert.equal(rogueSync.syncedCount, 0)
    assert.equal(rogueSync.lastError, 'Cart Hub pairing verification failed (check pairingToken)')
    assert.equal(roguePushCount, 0, 'Rogue Cart must receive ZERO pushed clips')

    const rogueHealthText = await (await fetch(`${rogueRecorder.url}/api/health`)).text()
    const rogueStatusText = await (await fetch(`${rogueRecorder.url}/api/cart/status`)).text()
    assert.ok(!rogueHealthText.includes(pairingToken), 'pairingToken leaked in rogue /api/health')
    assert.ok(!rogueStatusText.includes(pairingToken), 'pairingToken leaked in rogue /api/cart/status')

    const unpairedDir = join(tempRoot, 'unpaired')
    await writeClip(unpairedDir, '2026_TXHOU', '20260404_155000_TXHOU_Q23_field-side_66666666.mp4', 'unpaired-mp4-clip-bytes', {
      match_label: 'Q23',
      match_number: 23
    })
    const attemptsBeforeUnpaired = pairedPushAttempts
    unpairedRecorder = await startRecorder(unpairedDir, {
      RECORDER_CART_URL: pairedUrl
    })
    const unpairedSync = await (await fetch(`${unpairedRecorder.url}/api/cart/sync`, {
      method: 'POST',
      headers: { Origin: unpairedRecorder.url }
    })).json()
    assert.equal(unpairedSync.connected, true)
    assert.equal(unpairedSync.pairingRequired, true)
    assert.equal(unpairedSync.pendingCount, 1)
    assert.equal(unpairedSync.syncedCount, 0)
    assert.match(String(unpairedSync.lastError || ''), /pairingToken/)
    assert.equal(unpairedSync.lastError, 'Cart Hub requires pairingToken in Field Recorder config')
    assert.equal(pairedPushAttempts, attemptsBeforeUnpaired, 'Unpaired recorder must send 0 POST /api/media/push requests to paired Cart')

    // Pass 2 early HTTP 403 rejection should resolve cleanly without hanging.
    pairedMode = 'reject_403_early'
    const rejectDir = join(tempRoot, 'reject403')
    await writeClip(rejectDir, '2026_TXHOU', '20260404_160000_TXHOU_Q24_field-side_77777777.mp4', Buffer.alloc(256 * 1024, 0x42), {
      match_label: 'Q24',
      match_number: 24
    })
    rejectRecorder = await startRecorder(rejectDir, {
      RECORDER_CART_URL: pairedUrl,
      RECORDER_PAIRING_TOKEN: pairingToken
    })
    const rejectSync = await (await fetch(`${rejectRecorder.url}/api/cart/sync`, {
      method: 'POST',
      headers: { Origin: rejectRecorder.url }
    })).json()
    assert.equal(rejectSync.connected, true)
    assert.equal(rejectSync.pendingCount, 1)
    assert.equal(rejectSync.syncedCount, 0)
    assert.match(String(rejectSync.lastError || ''), /Cart Hub pairing rejected.*Nonce rejected/)

    // Pass 2 file truncation between Pass 1 hash/nonce and Pass 2 stream must trigger size guard.
    pairedMode = 'truncate_on_nonce'
    const truncDir = join(tempRoot, 'truncated')
    const truncClip = await writeClip(truncDir, '2026_TXHOU', '20260404_161000_TXHOU_Q25_field-side_88888888.mp4', 'truncate-me-clip-bytes', {
      match_label: 'Q25',
      match_number: 25
    })
    truncateTarget = { path: truncClip.filePath, size: truncClip.size }
    const truncConfigPath = join(tempRoot, 'trunc-recorder.config.json')
    await writeFile(truncConfigPath, JSON.stringify({ autoPushToCart: false }), 'utf8')
    truncRecorder = await startRecorder(truncDir, {
      RECORDER_CONFIG: truncConfigPath,
      RECORDER_CART_URL: pairedUrl,
      RECORDER_PAIRING_TOKEN: pairingToken
    })
    const truncSync = await (await fetch(`${truncRecorder.url}/api/cart/sync`, {
      method: 'POST',
      headers: { Origin: truncRecorder.url }
    })).json()
    assert.equal(truncSync.connected, true)
    assert.equal(truncSync.pendingCount, 1)
    assert.equal(truncSync.syncedCount, 0)
    assert.match(String(truncSync.lastError || ''), /File truncated during upload/)
    assert.equal((await stat(truncClip.filePath)).size, truncClip.size - 2)
    pairedMode = 'ok'
    truncateTarget = null
  } finally {
    await stopProcess(pairedRecorder?.child)
    await stopProcess(rogueRecorder?.child)
    await stopProcess(unpairedRecorder?.child)
    await stopProcess(rejectRecorder?.child)
    await stopProcess(truncRecorder?.child)
    await new Promise(resolve => pairedCart.close(resolve))
    await new Promise(resolve => rogueCart.close(resolve))
  }

  console.log('Passed: field-recorder security, pairing auth, SHA-256 ACK verification, duplicate ACK, offline resilience, disk 507 guards, FFmpeg ENOSPC, and draft recovery.')
} finally {
  await stopProcess(recorder?.child)
  await stopProcess(offlineRecorder?.child)
  await new Promise(resolve => mockCart.close(resolve))
  await rm(tempRoot, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 })
}
