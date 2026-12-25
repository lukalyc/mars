import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'

const appSource = await readFile(new URL('../recorder/app.js', import.meta.url), 'utf8')
const indexHtml = await readFile(new URL('../recorder/index.html', import.meta.url), 'utf8')
const baseCss = await readFile(new URL('../recorder/base.css', import.meta.url), 'utf8')
const styleCss = await readFile(new URL('../recorder/style.css', import.meta.url), 'utf8')

function createClassList() {
  const classes = new Set()
  return {
    add: name => classes.add(name),
    remove: name => classes.delete(name),
    contains: name => classes.has(name),
    toggle(name, force) {
      if (force === undefined) {
        if (classes.has(name)) {
          classes.delete(name)
          return false
        }
        classes.add(name)
        return true
      }
      if (force) classes.add(name)
      else classes.delete(name)
      return Boolean(force)
    }
  }
}

function createElement(id, extras = {}) {
  const listeners = new Map()
  const attrs = new Map()
  const el = {
    id,
    value: '',
    textContent: '',
    title: '',
    hidden: false,
    disabled: false,
    srcObject: null,
    src: '',
    dataset: {},
    children: [],
    classList: createClassList(),
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, [])
      listeners.get(type).push(fn)
    },
    removeEventListener(type, fn) {
      const list = listeners.get(type)
      if (!list) return
      const idx = list.indexOf(fn)
      if (idx !== -1) list.splice(idx, 1)
    },
    dispatchEvent(type, event = { preventDefault() {} }) {
      const list = listeners.get(type) || []
      return list.map(fn => fn(event))
    },
    async dispatchEventAsync(type, event = { preventDefault() {} }) {
      const list = listeners.get(type) || []
      const results = []
      for (const fn of list) results.push(await fn(event))
      return results
    },
    setAttribute(name, value) { attrs.set(name, String(value)) },
    getAttribute(name) { return attrs.get(name) ?? null },
    replaceChildren(...children) { this.children = children },
    querySelectorAll() { return [] },
    focus() {},
    reportValidity() { return true },
    ...extras
  }
  return el
}

function createTrack({ kind, label = '', readyState = 'live', settings = {} }) {
  const listeners = new Map()
  return {
    kind,
    label,
    readyState,
    stopped: false,
    getSettings: () => ({ ...settings }),
    stop() {
      this.stopped = true
      this.readyState = 'ended'
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, [])
      listeners.get(type).push(fn)
    },
    emit(type, event = {}) {
      for (const fn of listeners.get(type) || []) fn(event)
    }
  }
}

function createStream({ videoTracks = [], audioTracks = [] }) {
  return {
    getVideoTracks: () => videoTracks,
    getAudioTracks: () => audioTracks,
    getTracks: () => [...videoTracks, ...audioTracks]
  }
}

async function flushMicrotasks(turns = 12) {
  for (let i = 0; i < turns; i++) await Promise.resolve()
}

function makeJsonResponse(status, body) {
  const text = typeof body === 'string' ? body : JSON.stringify(body)
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => text
  }
}

function createHarness(options = {}) {
  const store = new Map(Object.entries(options.localStorage || {}))
  const localStorage = {
    getItem: key => (store.has(key) ? store.get(key) : null),
    setItem: (key, value) => store.set(key, String(value)),
    removeItem: key => store.delete(key)
  }

  const cardDrawCalls = []
  const cardCtx = {
    setTransform: (...args) => cardDrawCalls.push(['setTransform', ...args]),
    fillRect: (...args) => cardDrawCalls.push(['fillRect', ...args]),
    drawImage: (...args) => cardDrawCalls.push(['drawImage', ...args]),
    fillText: (...args) => cardDrawCalls.push(['fillText', ...args]),
    fillStyle: '',
    font: '',
    textAlign: ''
  }

  const elements = new Map()
  const add = (id, extras) => {
    const el = createElement(id, extras)
    elements.set(id, el)
    return el
  }

  add('preview', { hidden: true })
  add('video-input', { disabled: true })
  add('audio-input', { disabled: true })
  add('match-form')
  add('title-card', {
    hidden: true,
    getContext: () => cardCtx,
    toDataURL: () => 'data:image/png;base64,ZmFrZQ=='
  })
  add('error', { hidden: true })
  add('status')
  add('start', { disabled: true })
  add('stop', { hidden: true })
  add('connect')
  add('detect-audio', { disabled: true })
  const generateBtn = add('generate')
  const saveTitleBtn = add('save-title', { disabled: true })
  const savePlainBtn = add('save-plain')
  add('finish', {
    hidden: true,
    querySelectorAll: selector => (selector === 'button' ? [generateBtn, saveTitleBtn, savePlainBtn] : [])
  })
  add('cart-status')
  add('cart-sync', { hidden: true })
  add('cart-hint', { hidden: true })
  add('cart-hint-text')
  add('fill-from-cart')
  add('settings-tab')
  add('settings-panel', { hidden: true })
  add('elapsed', { textContent: '00:00' })
  add('apply', { disabled: true })
  add('waiting')
  add('signal', { textContent: 'Camera disconnected' })
  add('team-logo', {
    naturalWidth: 1000,
    naturalHeight: 800,
    decode: async () => {}
  })
  add('event')
  add('year')
  add('match')
  add('match-next')
  add('view', { value: 'Field-side' })
  add('events')

  // Intentionally omit 'eventCode' so getElementById('eventCode') returns null.
  assert.equal(elements.has('eventCode'), false)

  const recorders = []
  const supportedMimeTypes = options.supportedMimeTypes || new Set([
    'video/mp4;codecs=avc1.640034,mp4a.40.2',
    'video/mp4;codecs=avc1.640034',
    'video/webm;codecs=vp8,opus',
    'video/webm;codecs=vp8',
    'video/webm'
  ])

  class FakeMediaRecorder {
    static isTypeSupported(mimeType) {
      return supportedMimeTypes.has(mimeType)
    }

    constructor(stream, recorderOptions) {
      this.stream = stream
      this.options = recorderOptions
      this.state = 'inactive'
      this.stopCalls = 0
      this.listeners = new Map()
      recorders.push(this)
    }

    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, [])
      this.listeners.get(type).push(fn)
    }

    emit(type, event = {}) {
      for (const fn of this.listeners.get(type) || []) fn(event)
    }

    start() {
      this.state = 'recording'
    }

    stop() {
      if (this.state !== 'recording') return
      this.stopCalls++
      this.state = 'inactive'
      this.emit('stop')
    }
  }

  const fetchCalls = []
  const fetchFn = options.fetch || (async (path, init) => {
    fetchCalls.push({ path, init })
    if (path === '/api/library') return makeJsonResponse(200, [])
    if (path === '/api/cart/status') return makeJsonResponse(200, { configured: false })
    if (path === '/api/start') return makeJsonResponse(201, { id: 'sess-1' })
    if (path.startsWith('/api/chunk')) return makeJsonResponse(200, { bytes: 1024 })
    if (path.startsWith('/api/pending')) return makeJsonResponse(200, { available: true })
    if (path.startsWith('/api/publish')) {
      return makeJsonResponse(200, { location: 'Match Footage', event: '2026_TXHOU', duration: 12.3 })
    }
    return makeJsonResponse(200, '')
  })

  const docListeners = new Map()
  const winListeners = new Map()
  const document = {
    hidden: false,
    getElementById: id => elements.get(id) ?? null,
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, [])
      docListeners.get(type).push(fn)
    }
  }
  const window = {
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, [])
      winListeners.get(type).push(fn)
    }
  }

  class FakeOption {
    constructor(text = '', value = text) {
      this.text = text
      this.value = value
    }
  }

  class FakeImage {
    constructor() {
      this.src = ''
      this.naturalWidth = 1920
      this.naturalHeight = 1200
    }

    async decode() {}
  }

  let now = 0
  const mediaDevices = options.mediaDevices || {
    getUserMedia: async () => { throw new Error('getUserMedia not stubbed') },
    enumerateDevices: async () => []
  }

  const sandbox = {
    document,
    window,
    localStorage,
    fetch: fetchFn,
    navigator: { mediaDevices },
    MediaRecorder: FakeMediaRecorder,
    Option: FakeOption,
    Image: FakeImage,
    performance: { now: () => now },
    AbortSignal: { timeout: () => undefined },
    setInterval: () => 1,
    clearInterval: () => {},
    x3: { start() {}, stop() {}, setSending() {} }
  }

  const ctx = vm.createContext(sandbox)
  vm.runInContext(appSource, ctx, { filename: 'recorder/app.js' })

  const run = code => vm.runInContext(code, ctx)
  const el = id => elements.get(id)

  return {
    ctx,
    run,
    el,
    store,
    recorders,
    fetchCalls,
    cardDrawCalls,
    setNow: value => { now = value },
    setFetch: fn => { sandbox.fetch = fn },
    setMediaDevices: md => { sandbox.navigator.mediaDevices = md }
  }
}

async function runTests() {
  const tests = []
  const test = (name, fn) => tests.push({ name, fn })

  // 1. P0 byId('eventCode') crash fixed
  test('P0: generate title card works when getElementById("eventCode") returns null', async () => {
    const h = createHarness({
      localStorage: { 'robonauts-pending-recording': 'pending-123' }
    })
    await flushMicrotasks()
    assert.equal(h.ctx.document.getElementById('eventCode'), null)

    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q17',
      pendingCount: 0
    })})`)
    await h.el('fill-from-cart').dispatchEventAsync('click')
    assert.equal(h.run('cartEventCode'), 'TXHOU')
    assert.equal(h.el('event').value, 'TXHOU')
    assert.equal(h.el('year').value, '2026')
    assert.equal(h.el('match').value, 'Q17')
    assert.equal(h.el('finish').hidden, false)

    await h.el('generate').dispatchEventAsync('click')
    assert.equal(h.el('error').hidden, true)
    assert.equal(h.el('error').textContent, '')
    assert.equal(h.el('title-card').hidden, false)
    assert.equal(h.el('save-title').disabled, false)
    assert.ok(h.cardDrawCalls.length > 0)
  })

  // 2. metadata() eventCode guard
  test('metadata() attaches eventCode only when #event matches cartEventCode', async () => {
    const h = createHarness()
    await flushMicrotasks()

    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q17',
      pendingCount: 0
    })})`)
    await h.el('fill-from-cart').dispatchEventAsync('click')

    const matched = JSON.parse(h.run('JSON.stringify(metadata())'))
    assert.equal(matched.eventCode, 'TXHOU')
    assert.equal(matched.event, 'TXHOU')

    h.el('event').value = '  txhou  '
    const caseInsensitive = JSON.parse(h.run('JSON.stringify(metadata())'))
    assert.equal(caseInsensitive.eventCode, 'TXHOU')

    // Even before an input event, changing #event drops eventCode.
    h.el('event').value = 'Austin District'
    const changedWithoutEvent = JSON.parse(h.run('JSON.stringify(metadata())'))
    assert.equal('eventCode' in changedWithoutEvent, false)
    assert.equal(changedWithoutEvent.event, 'Austin District')

    // Firing input clears cartEventCode as well.
    h.el('event').dispatchEvent('input')
    assert.equal(h.run('cartEventCode'), '')
    const afterManualInput = JSON.parse(h.run('JSON.stringify(metadata())'))
    assert.equal('eventCode' in afterManualInput, false)
  })

  // 3. findCaptureAudioDevice
  test('findCaptureAudioDevice selects matching groupId or capture card label and rejects built-in mics', async () => {
    const h = createHarness()
    await flushMicrotasks()
    const findAudio = (videoDev, audioDevs) =>
      JSON.parse(h.run(`JSON.stringify(findCaptureAudioDevice(${JSON.stringify(videoDev)}, ${JSON.stringify(audioDevs)}))`))

    // Picks matching non-empty groupId over built-in mic.
    const sameGroup = findAudio(
      { deviceId: 'vid-1', groupId: 'grp-capture' },
      [
        { deviceId: 'mic-builtin', groupId: 'grp-laptop', label: 'Built-in Microphone' },
        { deviceId: 'mic-hdmi', groupId: 'grp-capture', label: 'USB Audio Device' }
      ]
    )
    assert.equal(sameGroup?.deviceId, 'mic-hdmi')

    // Never matches empty groupId even when both video and audio have groupId: ''.
    const emptyGroup = findAudio(
      { deviceId: 'vid-1', groupId: '' },
      [{ deviceId: 'aud-generic', groupId: '', label: 'USB Audio Device' }]
    )
    assert.equal(emptyGroup, null)

    // Picks capture card labels when groupId does not match.
    for (const label of [
      'HDMI Audio',
      'Elgato HD60 X',
      'Cam Link 4K',
      'Magewell USB Capture',
      'Macro Silicon USB3'
    ]) {
      const picked = findAudio(
        { deviceId: 'vid-1', groupId: 'grp-vid' },
        [
          { deviceId: 'mic-1', groupId: 'grp-other', label: 'Realtek Audio' },
          { deviceId: 'cap-1', groupId: 'grp-cap', label }
        ]
      )
      assert.equal(picked?.deviceId, 'cap-1', `Expected to pick capture device: ${label}`)
    }

    // Never picks built-in/laptop/Realtek/internal/array/headset/bluetooth/communications/webcam/integrated mics
    // nor default/communications deviceIds even if groupId matches or label contains HDMI.
    const rejected = [
      { deviceId: 'default', groupId: 'grp-vid', label: 'HDMI Capture' },
      { deviceId: 'communications', groupId: 'grp-vid', label: 'HDMI Capture' },
      { deviceId: '', groupId: 'grp-vid', label: 'HDMI Capture' },
      { deviceId: '   ', groupId: 'grp-vid', label: 'HDMI Capture' },
      { deviceId: 'm1', groupId: 'grp-vid', label: 'Built-in Laptop Mic' },
      { deviceId: 'm2', groupId: 'grp-vid', label: 'Microphone (Elgato)' },
      { deviceId: 'm3', groupId: 'grp-vid', label: 'Realtek(R) Audio' },
      { deviceId: 'm4', groupId: 'grp-vid', label: 'Internal Audio' },
      { deviceId: 'm5', groupId: 'grp-vid', label: 'Array (HDMI Capture)' },
      { deviceId: 'm6', groupId: 'grp-vid', label: 'Headset Capture' },
      { deviceId: 'm7', groupId: 'grp-vid', label: 'Bluetooth Audio' },
      { deviceId: 'm8', groupId: 'grp-vid', label: 'Communications Device' },
      { deviceId: 'm9', groupId: 'grp-vid', label: 'Webcam Capture' },
      { deviceId: 'm10', groupId: 'grp-vid', label: 'Integrated Audio' },
      { deviceId: 'm11', groupId: 'grp-vid', label: 'AirPods Hands-Free' }
    ]
    assert.equal(findAudio({ deviceId: 'vid-1', groupId: 'grp-vid' }, rejected), null)

    // Returns null when only built-in mics exist.
    assert.equal(
      findAudio(
        { deviceId: 'vid-1', groupId: 'grp-vid' },
        [
          { deviceId: 'default', groupId: 'g1', label: 'Default - Microphone Array (Realtek)' },
          { deviceId: 'communications', groupId: 'g1', label: 'Communications - Internal Mic' },
          { deviceId: 'built-in', groupId: 'g1', label: 'Laptop Built-in Microphone' }
        ]
      ),
      null
    )
  })

  // 4. Video-only recording & NO audio-drop abort
  test('video-only stream enables Start and chooses video-only MediaRecorder options', async () => {
    const videoTrack = createTrack({
      kind: 'video',
      label: 'Cam Link 4K',
      settings: { deviceId: 'vid-1', width: 3840, height: 2160, frameRate: 60 }
    })
    const h = createHarness({
      mediaDevices: {
        getUserMedia: async () => createStream({ videoTracks: [videoTrack], audioTracks: [] }),
        enumerateDevices: async () => [
          { kind: 'videoinput', deviceId: 'vid-1', groupId: 'grp-cap', label: 'Cam Link 4K' },
          { kind: 'audioinput', deviceId: 'mic-1', groupId: 'grp-sys', label: 'Microphone Array (Realtek)' }
        ]
      }
    })
    await flushMicrotasks()

    await h.el('connect').dispatchEventAsync('click')
    await flushMicrotasks()
    assert.equal(h.el('start').disabled, false)
    assert.equal(h.el('error').hidden, true)
    assert.match(h.el('status').textContent, /video only/i)

    await h.el('start').dispatchEventAsync('click')
    assert.equal(h.recorders.length, 1)
    const recorder = h.recorders[0]
    assert.equal(recorder.options.mimeType, 'video/mp4;codecs=avc1.640034')
    assert.equal(recorder.options.audioBitsPerSecond, undefined)
    assert.equal('audioBitsPerSecond' in recorder.options, false)
    assert.equal(recorder.options.videoBitsPerSecond, 45_000_000)
  })

  test('audio track ended during active recording continues video-only without calling recorder.stop()', async () => {
    const initialVideoTrack = createTrack({
      kind: 'video',
      label: 'Cam Link 4K',
      settings: { deviceId: 'vid-1', width: 1920, height: 1080, frameRate: 60 }
    })
    const upgradedVideoTrack = createTrack({
      kind: 'video',
      label: 'Cam Link 4K',
      settings: { deviceId: 'vid-1', width: 1920, height: 1080, frameRate: 60 }
    })
    const audioTrack = createTrack({ kind: 'audio', label: 'HDMI Audio' })
    let callCount = 0
    const h = createHarness({
      mediaDevices: {
        getUserMedia: async () => {
          callCount++
          return callCount === 1
            ? createStream({ videoTracks: [initialVideoTrack], audioTracks: [] })
            : createStream({ videoTracks: [upgradedVideoTrack], audioTracks: [audioTrack] })
        },
        enumerateDevices: async () => [
          { kind: 'videoinput', deviceId: 'vid-1', groupId: 'grp-cap', label: 'Cam Link 4K' },
          { kind: 'audioinput', deviceId: 'aud-1', groupId: 'grp-cap', label: 'HDMI Audio' }
        ]
      }
    })
    await flushMicrotasks()

    await h.el('connect').dispatchEventAsync('click')
    await flushMicrotasks()
    assert.equal(h.el('start').disabled, false)
    await h.el('start').dispatchEventAsync('click')
    assert.equal(h.recorders.length, 1)
    const recorder = h.recorders[0]
    assert.equal(recorder.options.audioBitsPerSecond, 192_000)
    assert.equal(recorder.state, 'recording')

    audioTrack.readyState = 'ended'
    audioTrack.emit('ended')
    assert.equal(recorder.stopCalls, 0)
    assert.equal(recorder.state, 'recording')
    assert.match(h.el('status').textContent, /continuing video-only/i)
  })

  test('video track ended surfaces visible error both when idle and when recording', async () => {
    const idleVideoTrack = createTrack({
      kind: 'video',
      label: 'Cam Link 4K',
      settings: { deviceId: 'vid-1', width: 1920, height: 1080, frameRate: 60 }
    })
    const hIdle = createHarness({
      mediaDevices: {
        getUserMedia: async () => createStream({ videoTracks: [idleVideoTrack] }),
        enumerateDevices: async () => [
          { kind: 'videoinput', deviceId: 'vid-1', groupId: 'grp-cap', label: 'Cam Link 4K' }
        ]
      }
    })
    await flushMicrotasks()
    await hIdle.el('connect').dispatchEventAsync('click')
    await flushMicrotasks()
    assert.equal(hIdle.el('error').hidden, true)

    idleVideoTrack.readyState = 'ended'
    idleVideoTrack.emit('ended')
    assert.equal(hIdle.el('error').hidden, false)
    assert.match(hIdle.el('error').textContent, /camera disconnected/i)
    assert.match(hIdle.el('error').textContent, /enable camera/i)
    assert.equal(hIdle.el('start').disabled, true)

    const activeVideoTrack = createTrack({
      kind: 'video',
      label: 'Cam Link 4K',
      settings: { deviceId: 'vid-1', width: 1920, height: 1080, frameRate: 60 }
    })
    const hActive = createHarness({
      mediaDevices: {
        getUserMedia: async () => createStream({ videoTracks: [activeVideoTrack] }),
        enumerateDevices: async () => [
          { kind: 'videoinput', deviceId: 'vid-1', groupId: 'grp-cap', label: 'Cam Link 4K' }
        ]
      }
    })
    await flushMicrotasks()
    await hActive.el('connect').dispatchEventAsync('click')
    await flushMicrotasks()
    await hActive.el('start').dispatchEventAsync('click')
    assert.equal(hActive.recorders[0].stopCalls, 0)

    activeVideoTrack.readyState = 'ended'
    activeVideoTrack.emit('ended')
    assert.equal(hActive.el('error').hidden, false)
    assert.match(hActive.el('error').textContent, /camera disconnected/i)
    assert.match(hActive.el('error').textContent, /recording stopped/i)
    assert.equal(hActive.recorders[0].stopCalls, 1)
  })

  // 5. Match label formatting, +1, safe auto-fill, and unconditional manual Fill
  test('formatMatchLabel and incrementMatchLabel handle playoff conversion and increments', async () => {
    const h = createHarness()
    await flushMicrotasks()

    assert.equal(h.run("formatMatchLabel('E14', 2026)"), 'F1')
    assert.equal(h.run("formatMatchLabel('E16', 2026)"), 'F3')
    assert.equal(h.run("formatMatchLabel('E13', 2026)"), 'E13')
    assert.equal(h.run("formatMatchLabel('E14', 2022)"), 'E14')
    assert.equal(h.run("formatMatchLabel('Q17', 2026)"), 'Q17')

    assert.equal(h.run("incrementMatchLabel('Q17', '')"), 'Q18')
    assert.equal(h.run("incrementMatchLabel('F1', '')"), 'F2')
    assert.equal(h.run("incrementMatchLabel('P3', '')"), 'P4')
    assert.equal(h.run("incrementMatchLabel('E5', '')"), 'E6')
    assert.equal(h.run("incrementMatchLabel('', 'Q17')"), 'Q18')
    assert.equal(h.run("incrementMatchLabel('', '')"), 'Q1')
  })

  test('safe Cart auto-fill, unconditional Fill from Cart, and inline +1 button behave properly', async () => {
    const h = createHarness({
      localStorage: {
        'recorder-event': 'Stale District',
        'recorder-year': '2025'
      }
    })
    await flushMicrotasks()

    // Safe auto-fill fills empty #match, leaves stale non-empty #event alone.
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'E14',
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, 'F1')
    assert.equal(h.el('event').value, 'Stale District')
    assert.equal(h.el('year').value, '2025')

    // After user edits #match (input event), auto-fill does not overwrite it.
    h.el('match').value = 'Q42'
    h.el('match').dispatchEvent('input')
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'E15',
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, 'Q42')

    // Unconditional manual Fill from Cart overwrites stale #event, updates #year and normalized #match, persists localStorage.
    await h.el('fill-from-cart').dispatchEventAsync('click')
    assert.equal(h.el('event').value, 'TXHOU')
    assert.equal(h.el('year').value, '2026')
    assert.equal(h.el('match').value, 'F2')
    assert.equal(h.store.get('recorder-event'), 'TXHOU')
    assert.equal(h.store.get('recorder-year'), '2026')

    // Switch Cart back to E14 and click Fill again to confirm E14 -> F1 normalization on manual fill.
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'E14',
      pendingCount: 0
    })})`)
    await h.el('fill-from-cart').dispatchEventAsync('click')
    assert.equal(h.el('match').value, 'F1')

    // Generate preview, then click inline +1: increments #match, marks manual edit, clears title-card preview.
    await h.el('generate').dispatchEventAsync('click')
    assert.equal(h.el('title-card').hidden, false)
    assert.equal(h.el('save-title').disabled, false)

    h.el('match-next').dispatchEvent('click')
    assert.equal(h.el('match').value, 'F2')
    assert.equal(h.el('title-card').hidden, true)
    assert.equal(h.el('save-title').disabled, true)
    assert.equal(h.run('matchManuallyEdited'), true)

    // Subsequent Cart sync must not overwrite the manually incremented match.
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q9',
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, 'F2')
  })

  // 6. Defensive request()
  test('request() handles HTML 502, JSON 507 error payload, and empty 200 body', async () => {
    const h = createHarness()
    await flushMicrotasks()
    const VmError = h.run('Error')
    const VmSyntaxError = h.run('SyntaxError')

    h.setFetch(async () => makeJsonResponse(502, '<html>502 Bad Gateway</html>'))
    await assert.rejects(
      () => h.run("request('/api/cart/status')"),
      err => {
        assert.ok(err instanceof VmError)
        assert.ok(!(err instanceof VmSyntaxError))
        assert.equal(err.message, 'Request failed (HTTP 502)')
        return true
      }
    )

    h.setFetch(async () => makeJsonResponse(507, { error: 'Disk full' }))
    await assert.rejects(
      () => h.run("request('/api/start', { method: 'POST' })"),
      err => {
        assert.ok(err instanceof VmError)
        assert.equal(err.message, 'Disk full')
        return true
      }
    )

    h.setFetch(async () => makeJsonResponse(200, ''))
    assert.equal(await h.run("request('/api/empty')"), null)
  })

  // 7. Static CSS & HTML checks
  test('static CSS, HTML, and classic script checks pass', () => {
    const disabledRule = /button:disabled\s*\{([^}]*)\}/.exec(baseCss)
    assert.ok(disabledRule, 'Expected button:disabled rule in base.css')
    assert.match(disabledRule[1], /cursor\s*:\s*not-allowed/)
    assert.doesNotMatch(disabledRule[1], /cursor\s*:\s*wait/)

    const mediaWidths = Array.from(
      styleCss.matchAll(/@media\s*\(\s*max-width\s*:\s*(\d+)px\s*\)/g),
      match => Number(match[1])
    )
    assert.deepEqual(mediaWidths, [1100, 950, 720, 520])
    for (let i = 1; i < mediaWidths.length; i++) {
      assert.ok(mediaWidths[i] < mediaWidths[i - 1], `Expected descending max-width order: ${mediaWidths}`)
    }

    assert.match(indexHtml, /<button\b[^>]*\bid="match-next"[^>]*>/)
    assert.match(indexHtml, /\bid="save-plain-note"/)
    assert.doesNotMatch(appSource, /^\s*export\b/m)
  })

  for (const { name, fn } of tests) {
    await fn()
    console.log(`  ok - ${name}`)
  }
  console.log(`Passed: ${tests.length} field-recorder UX unit tests.`)
}

await runTests()
