import { spawn, execFileSync } from 'node:child_process'
import { once } from 'node:events'
import { mkdtemp, mkdir, readFile, readdir, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import assert from 'node:assert/strict'

const fixture = await mkdtemp(join(tmpdir(), 'field-recorder-smoke-'))
const footage = join(fixture, 'footage')
const fixtureVideo = join(fixture, 'fixture.webm')
const fixtureCard = join(fixture, 'card.png')
const recorder = new URL('../recorder.mjs', import.meta.url)
const ffmpeg = process.env.RECORDER_FFMPEG || 'ffmpeg'
const ffprobe = process.env.RECORDER_FFPROBE || 'ffprobe'
const exec = (file, args) => execFileSync(file, args, { windowsHide: true })

async function start() {
  const child = spawn(process.execPath, [fileURLToPath(recorder)], {
    env: { ...process.env, RECORDER_DATA: footage, RECORDER_PORT: '0', RECORDER_CART_URL: '' },
    windowsHide: true, stdio: ['ignore', 'pipe', 'inherit']
  })
  const url = await new Promise((resolve, reject) => {
    let text = ''
    const timer = setTimeout(() => { child.kill(); reject(Error('Recorder launch timed out')) }, 10000)
    child.once('exit', code => { clearTimeout(timer); reject(Error('Recorder exited: ' + code)) })
    child.once('error', error => { clearTimeout(timer); reject(error) })
    child.stdout.on('data', chunk => {
      text += chunk
      const found = text.match(/http:\/\/127\.0\.0\.1:\d+/)
      if (found) { clearTimeout(timer); resolve(found[0]) }
    })
  })
  return { child, url }
}
async function stop(child) {
  if (child.exitCode !== null || child.signalCode !== null) return
  const exited = once(child, 'exit')
  child.kill()
  await exited
}

await mkdir(footage)
exec(ffmpeg, ['-v','error','-f','lavfi','-i','testsrc2=size=160x90:rate=30','-f','lavfi','-i','sine=frequency=440:sample_rate=48000','-t','2','-c:v','libvpx-vp9','-c:a','libopus',fixtureVideo])
exec(ffmpeg, ['-v','error','-f','lavfi','-i','color=black:size=160x90','-frames:v','1','-threads','1',fixtureCard])
const card = 'data:image/png;base64,' + (await readFile(fixtureCard)).toString('base64')
const clip = await readFile(fixtureVideo)
let session = await start()
const get = path => fetch(session.url + path)
const post = (path, body) => fetch(session.url + path, {method:'POST', headers:{origin:session.url}, body})
try {
  const html = await (await get('/')).text()
  assert.match(html, /ROBONAUTS MATCH RECORDER/)
  assert.doesNotMatch(html, /id="(?:viewer|receiving|pc-status)"/)
  for (const file of ['app.js','x3.js','style.css','recorder.css','robot-stars.svg','robonauts-logo.png']) {
    const response = await get('/'+file)
    assert.equal(response.status, 200)
    await response.arrayBuffer()
  }
  for (const path of ['/api/received','/api/play','/api/offload-status']) {
    const response = await get(path)
    assert.equal(response.status, 404)
    await response.arrayBuffer()
  }
  for (const withCard of [true, false]) {
    const matchLabel = withCard ? 'Q17' : 'Q18'
    const opened = await post('/api/start')
    assert.equal(opened.status, 201)
    const {id} = await opened.json()
    const split = Math.floor(clip.length / 2)
    for (const [offset, chunk] of [[0,clip.subarray(0,split)],[split,clip.subarray(split)]]) {
      const sent = await post('/api/chunk?id='+id+'&offset='+offset, chunk)
      assert.equal(sent.status, 200)
      assert.equal((await sent.json()).bytes, offset + chunk.length)
    }
    assert.equal((await readdir(join(footage,'Deprioritized Footage'))).length, withCard ? 0 : 1)
    if (withCard) {
      await stop(session.child)
      session = await start()
      assert.equal((await (await get('/api/pending?id='+id)).json()).available, true)
    }
    const payload = {
      event:'Test Event',year:'2027',match:matchLabel,view:'Field-side',card:withCard?card:undefined
    }
    if (!withCard) payload.eventCode = 'TXHOU'
    const response = await post('/api/publish?id='+id,JSON.stringify(payload))
    const result = await response.json()
    assert.equal(response.status, 200, JSON.stringify(result))
    assert.equal(result.card, withCard)
    assert.equal(result.location, 'Deprioritized Footage')
    const expectedSlug = withCard ? 'Test_Event' : 'TXHOU'
    assert.equal(result.event, `2027_${expectedSlug}`)
    assert.match(result.name, new RegExp(`^\\d{8}_\\d{6}_${expectedSlug}_${matchLabel}_field-side_[a-f0-9]{8}\\.mp4$`))
    assert.ok(Math.abs(result.duration - 2) < 0.15)
    const path = join(footage,result.location,result.event,result.name)
    const sidecarPath = join(footage,result.location,result.event,result.sidecar)
    const sidecar = JSON.parse(await readFile(sidecarPath, 'utf8'))
    assert.equal(sidecar.event_code, withCard ? null : 'TXHOU')
    assert.equal(sidecar.event_display_name, 'Test Event')
    assert.equal(sidecar.match_type, 'Q')
    assert.equal(sidecar.match_number, withCard ? 17 : 18)
    assert.equal(sidecar.title_card_seconds, withCard ? 1.0 : 0.0)
    assert.equal(sidecar.camera_view, 'Field-side')
    assert.match(sidecar.sha256, /^[a-f0-9]{64}$/)
    const probe = JSON.parse(exec(ffprobe,['-v','error','-show_streams','-show_format','-of','json',path]))
    const video = probe.streams.find(s => s.codec_type==='video')
    assert.equal(video.codec_name, 'h264')
    assert.equal(video.pix_fmt, 'yuv420p')
    assert.equal(probe.streams.find(s => s.codec_type==='audio').codec_name, 'aac')
    assert.ok(Math.abs(Number(probe.format.duration) - (withCard ? 3 : 2)) < 0.2)
    const mp4 = await readFile(path)
    assert.ok(mp4.indexOf('moov') > 0 && mp4.indexOf('moov') < mp4.indexOf('mdat'))
    assert.equal((await readdir(join(footage,'Pending'))).length, 0)
  }
  console.log('Passed: offline assets, recovery after restart, canonical exports, sidecars, and H.264/AAC fast-start MP4 output.')
} finally {
  await stop(session.child)
  await rm(fixture, { recursive: true, force: true })
}
