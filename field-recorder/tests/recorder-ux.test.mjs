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

  class FakeMediaStream {
    constructor(tracks = []) {
      this._tracks = [...tracks]
    }
    getVideoTracks() {
      return this._tracks.filter(track => track.kind === 'video')
    }
    getAudioTracks() {
      return this._tracks.filter(track => track.kind === 'audio')
    }
    getTracks() {
      return [...this._tracks]
    }
  }

  const sandbox = {
    document,
    window,
    localStorage,
    fetch: fetchFn,
    navigator: { mediaDevices },
    MediaRecorder: FakeMediaRecorder,
    MediaStream: FakeMediaStream,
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
      { deviceId: 'm11', groupId: 'grp-vid', label: 'AirPods Hands-Free' },
      { deviceId: 'm12', groupId: 'grp-vid', label: 'Laptop Mic' },
      { deviceId: 'm13', groupId: 'grp-vid', label: 'Intel(R) Smart Sound Technology (DMIC)' },
      { deviceId: 'm14', groupId: 'grp-vid', label: '' },
      { deviceId: 'm15', groupId: 'grp-vid', label: '   ' }
    ]
    assert.equal(findAudio({ deviceId: 'vid-1', groupId: 'grp-vid' }, rejected), null)

    // Rejects same-groupId audio when the video device itself is a built-in webcam.
    assert.equal(
      findAudio(
        { deviceId: 'vid-webcam', groupId: 'grp-wc', label: 'Built-in Webcam' },
        [{ deviceId: 'aud-wc', groupId: 'grp-wc', label: 'USB Audio Device' }]
      ),
      null
    )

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

  test('connectCamera falls back silently when audio upgrade fails and skips auto-detect for explicit audioId ""', async () => {
    const videoTrack = createTrack({
      kind: 'video',
      label: 'Cam Link 4K',
      settings: { deviceId: 'vid-1', width: 3840, height: 2160, frameRate: 60 }
    })
    const gumCalls = []
    const hFallback = createHarness({
      mediaDevices: {
        getUserMedia: async constraints => {
          gumCalls.push(constraints)
          if (gumCalls.length === 1) return createStream({ videoTracks: [videoTrack], audioTracks: [] })
          throw new Error('Capture audio busy')
        },
        enumerateDevices: async () => [
          { kind: 'videoinput', deviceId: 'vid-1', groupId: 'grp-cap', label: 'Cam Link 4K' },
          { kind: 'audioinput', deviceId: 'aud-1', groupId: 'grp-cap', label: 'HDMI Audio' }
        ]
      }
    })
    await flushMicrotasks()

    await hFallback.el('connect').dispatchEventAsync('click')
    await flushMicrotasks()
    assert.equal(gumCalls.length, 2)
    assert.equal(gumCalls[0].audio, false)
    assert.equal(gumCalls[1].audio.deviceId.exact, 'aud-1')
    assert.equal(videoTrack.stopped, false)
    assert.equal(hFallback.el('error').hidden, true)
    assert.equal(hFallback.el('preview').hidden, false)
    assert.equal(hFallback.el('start').disabled, false)
    assert.equal(hFallback.run('selectedAudio'), '')
    assert.match(hFallback.el('status').textContent, /video only/i)

    const noAudioVideoTrack = createTrack({
      kind: 'video',
      label: 'Cam Link 4K',
      settings: { deviceId: 'vid-1', width: 3840, height: 2160, frameRate: 60 }
    })
    const noAudioGumCalls = []
    const hNoAudio = createHarness({
      mediaDevices: {
        getUserMedia: async constraints => {
          noAudioGumCalls.push(constraints)
          return createStream({ videoTracks: [noAudioVideoTrack], audioTracks: [] })
        },
        enumerateDevices: async () => [
          { kind: 'videoinput', deviceId: 'vid-1', groupId: 'grp-cap', label: 'Cam Link 4K' },
          { kind: 'audioinput', deviceId: 'aud-1', groupId: 'grp-cap', label: 'HDMI Audio' }
        ]
      }
    })
    await flushMicrotasks()

    await hNoAudio.run("connectCamera('vid-1', '')")
    assert.equal(noAudioGumCalls.length, 1)
    assert.equal(noAudioGumCalls[0].audio, false)
    assert.equal(hNoAudio.el('start').disabled, false)
    assert.equal(hNoAudio.run('selectedAudio'), '')
    assert.match(hNoAudio.el('status').textContent, /video only/i)
  })

  test('connectCamera cleans up stream when enumerateDevices() rejects', async () => {
    const videoTrack = createTrack({
      kind: 'video',
      label: 'Cam Link 4K',
      settings: { deviceId: 'vid-1', width: 3840, height: 2160, frameRate: 60 }
    })
    const h = createHarness({
      mediaDevices: {
        getUserMedia: async () => createStream({ videoTracks: [videoTrack], audioTracks: [] }),
        enumerateDevices: async () => { throw new Error('Device list failed') }
      }
    })
    await flushMicrotasks()

    await h.el('connect').dispatchEventAsync('click')
    await flushMicrotasks()
    assert.equal(videoTrack.stopped, true)
    assert.equal(videoTrack.readyState, 'ended')
    assert.equal(h.run('stream'), null)
    assert.equal(h.el('preview').hidden, true)
    assert.equal(h.el('preview').srcObject, null)
    assert.equal(h.el('waiting').hidden, false)
    assert.equal(h.el('signal').textContent, 'Camera disconnected')
    assert.equal(h.el('start').disabled, true)
    assert.equal(h.el('error').hidden, false)
    assert.equal(h.el('error').textContent, 'Device list failed')
  })

  test('idle audio drop clears selectedAudio and Start passes a video-only MediaStream to MediaRecorder', async () => {
    const initialVideoTrack = createTrack({
      kind: 'video',
      label: 'Cam Link 4K',
      settings: { deviceId: 'vid-1', width: 3840, height: 2160, frameRate: 60 }
    })
    const upgradedVideoTrack = createTrack({
      kind: 'video',
      label: 'Cam Link 4K',
      settings: { deviceId: 'vid-1', width: 3840, height: 2160, frameRate: 60 }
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
    assert.equal(h.run('selectedAudio'), 'aud-1')

    audioTrack.readyState = 'ended'
    audioTrack.emit('ended')
    assert.equal(h.run('selectedAudio'), '')
    assert.match(h.el('status').textContent, /video only/i)

    await h.el('start').dispatchEventAsync('click')
    assert.equal(h.recorders.length, 1)
    const recorder = h.recorders[0]
    assert.equal(recorder.stream.getAudioTracks().length, 0)
    assert.equal(recorder.stream.getVideoTracks().length, 1)
    assert.equal(recorder.stream.getVideoTracks()[0], upgradedVideoTrack)
    assert.equal(recorder.options.mimeType, 'video/mp4;codecs=avc1.640034')
    assert.equal('audioBitsPerSecond' in recorder.options, false)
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
    assert.equal(h.run("incrementMatchLabel('F3', '')"), 'F3')
    assert.equal(h.run("incrementMatchLabel('E13', '', 2026)"), 'F1')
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

  test('renderCartStatus surfaces errors accurately and preserves manual year, event, and post-save match guards', async () => {
    const h = createHarness()
    await flushMicrotasks()

    // Non-"Cart Hub unreachable" error alone shows in #cart-hint with #fill-from-cart hidden.
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: false,
      lastError: 'Auth token rejected',
      pendingCount: 0
    })})`)
    assert.equal(h.el('cart-hint').hidden, false)
    assert.equal(h.el('fill-from-cart').hidden, true)
    assert.equal(h.el('cart-hint-text').textContent, 'Cart error: Auth token rejected')
    assert.equal(h.el('cart-status').dataset.state, 'error')

    // Error + connected with activeParts shows both active context and error.
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q17',
      lastError: 'Upload failed (HTTP 500)',
      pendingCount: 1
    })})`)
    assert.equal(h.el('cart-hint').hidden, false)
    assert.equal(h.el('fill-from-cart').hidden, false)
    assert.equal(h.el('cart-hint-text').textContent, 'Cart active: 2026 TXHOU · Q17 — Cart error: Upload failed (HTTP 500)')

    // Error + !connected with stale activeParts hides #fill-from-cart.
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: false,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q17',
      lastError: 'Upload failed (HTTP 500)',
      pendingCount: 1
    })})`)
    assert.equal(h.el('cart-hint').hidden, false)
    assert.equal(h.el('fill-from-cart').hidden, true)
    assert.equal(h.el('cart-hint-text').textContent, 'Cart error: Upload failed (HTTP 500)')

    // "Cart Hub unreachable" stays suppressed from #cart-hint error copy.
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: false,
      lastError: 'Cart Hub unreachable',
      pendingCount: 0
    })})`)
    assert.equal(h.el('cart-hint').hidden, true)
    assert.equal(h.el('cart-status').dataset.state, 'offline')

    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q17',
      lastError: 'Cart Hub unreachable',
      pendingCount: 0
    })})`)
    assert.equal(h.el('cart-hint').hidden, false)
    assert.equal(h.el('fill-from-cart').hidden, false)
    assert.equal(h.el('cart-hint-text').textContent, 'Cart active: 2026 TXHOU · Q17')
    assert.doesNotMatch(h.el('cart-hint-text').textContent, /Cart Hub unreachable/i)

    // Manually typing the current calendar year is not overwritten by Cart's activeEventYear.
    const currentYear = String(new Date().getFullYear())
    const otherYear = Number(currentYear) - 1
    const hManual = createHarness()
    await flushMicrotasks()
    hManual.el('year').value = currentYear
    hManual.el('year').dispatchEvent('input')
    hManual.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: otherYear,
      activeMatchLabel: 'Q1',
      pendingCount: 0
    })})`)
    assert.equal(hManual.el('year').value, currentYear)

    // Manually typing #event matching Cart's code does not re-arm cartEventCode or overwrite on event switch.
    const hEvent = createHarness()
    await flushMicrotasks()
    hEvent.el('event').value = 'TXHOU'
    hEvent.el('event').dispatchEvent('input')
    hEvent.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q1',
      pendingCount: 0
    })})`)
    assert.equal(hEvent.run('cartEventCode'), '')
    assert.equal(hEvent.el('event').value, 'TXHOU')
    hEvent.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXAUS',
      activeEventYear: 2026,
      activeMatchLabel: 'Q2',
      pendingCount: 0
    })})`)
    assert.equal(hEvent.el('event').value, 'TXHOU')
    assert.equal(hEvent.run('cartEventCode'), '')

    // Post-save lastSavedMatch is not refilled by Cart until Cart advances to a different match label.
    const hSaved = createHarness({
      localStorage: { 'robonauts-pending-recording': 'pending-saved-1' }
    })
    await flushMicrotasks()
    hSaved.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q17',
      pendingCount: 0
    })})`)
    await hSaved.el('fill-from-cart').dispatchEventAsync('click')
    hSaved.el('save-plain').dispatchEvent('click')
    await flushMicrotasks(30)
    assert.equal(hSaved.run('saving'), false)
    assert.equal(hSaved.run('lastSavedMatch'), 'Q17')
    assert.equal(hSaved.el('match').value, '')

    hSaved.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q17',
      pendingCount: 0
    })})`)
    assert.equal(hSaved.el('match').value, '')

    hSaved.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'q17',
      pendingCount: 0
    })})`)
    assert.equal(hSaved.el('match').value, '')

    hSaved.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q18',
      pendingCount: 0
    })})`)
    assert.equal(hSaved.el('match').value, 'Q18')
  })

  test('parseMatchRank, regressive auto-fill guard, replay handling, and provenance hints work accurately', async () => {
    const h = createHarness({
      localStorage: { 'robonauts-pending-recording': 'pending-rank-1' }
    })
    await flushMicrotasks()

    // parseMatchRank ordering and format support (P < Q < E, Finals F1-F3, Test/F4/invalid -> null)
    assert.equal(h.run("parseMatchRank('Q42')"), h.run("parseMatchRank('Q 42')"))
    assert.equal(h.run("parseMatchRank('Q42')"), h.run("parseMatchRank('Qual 42')"))
    assert.equal(h.run("parseMatchRank('Q042')"), h.run("parseMatchRank('QM 42')"))
    assert.ok(h.run("parseMatchRank('P10') < parseMatchRank('Q1')"))
    assert.ok(h.run("parseMatchRank('Q42') < parseMatchRank('Q43')"))
    assert.ok(h.run("parseMatchRank('Q42') < parseMatchRank('E1')"))
    assert.ok(h.run("parseMatchRank('P12') < parseMatchRank('Q5')"))
    assert.ok(h.run("parseMatchRank('E1') < parseMatchRank('Playoff 2')"))
    assert.equal(h.run("parseMatchRank('F1', 2026)"), h.run("parseMatchRank('E14', 2026)"))
    assert.equal(h.run("parseMatchRank('F1', 2026)"), h.run("parseMatchRank('F 1', 2026)"))
    assert.equal(h.run("parseMatchRank('F1', 2026)"), h.run("parseMatchRank('F01', 2026)"))
    assert.equal(h.run("parseMatchRank('F1', 2026)"), h.run("parseMatchRank('Final 1', 2026)"))
    assert.equal(h.run("parseMatchRank('F2', 2026)"), h.run("parseMatchRank('Finals 2', 2026)"))
    assert.ok(h.run("parseMatchRank('E13', 2026) < parseMatchRank('F1', 2026)"))
    assert.ok(h.run("parseMatchRank('F1', 2026) < parseMatchRank('F2', 2026)"))
    assert.ok(h.run("parseMatchRank('F2', 2026) < parseMatchRank('F3', 2026)"))
    assert.equal(h.run("parseMatchRank('F1', 2022)"), null)
    assert.equal(h.run("parseMatchRank('F0', 2026)"), null)
    assert.equal(h.run("parseMatchRank('F4', 2026)"), null)
    assert.equal(h.run("parseMatchRank('Test')"), null)
    assert.equal(h.run("parseMatchRank('Test 1')"), null)
    assert.equal(h.run("parseMatchRank('Q0')"), null)
    assert.equal(h.run("parseMatchRank('Q-5')"), null)
    assert.equal(h.run("parseMatchRank('Q1.5')"), null)
    assert.equal(h.run("parseMatchRank('Q1000000')"), null)
    assert.equal(h.run("parseMatchRank('Q99999999999999999999')"), null)
    assert.equal(h.run("parseMatchRank('')"), null)

    // Save Q42 (no replay metadata on Cart)
    h.el('event').value = 'TXHOU'
    h.el('year').value = '2026'
    h.el('match').value = 'Q42'
    h.el('save-plain').dispatchEvent('click')
    await flushMicrotasks(30)
    assert.equal(h.run('lastSavedMatch'), 'Q42')
    assert.equal(h.store.get('recorder-last-event'), '')
    assert.equal(h.store.get('recorder-last-year'), '2026')
    assert.equal(h.store.get('recorder-last-replay'), '0')
    assert.equal(h.el('match').value, '')

    // Stale Cart Q41 does NOT auto-fill backwards, but keeps manual Fill from Cart visible & working.
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q41',
      activeMatchSource: '  DS_FMS  ',
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, '')
    assert.equal(h.el('cart-hint').hidden, false)
    assert.equal(h.el('fill-from-cart').hidden, false)
    assert.equal(h.el('fill-from-cart').disabled, false)
    assert.equal(h.el('cart-hint-text').textContent, 'Cart active: 2026 TXHOU · Q41 · DS FMS')

    // Alternate spacing for the same rank (Q 42) without replay also stays suppressed.
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q 42',
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, '')

    // Trimmed lastSavedMatch still guards against stale/equal matches.
    h.run("lastSavedMatch = ' Q42 '")
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, '')
    h.run("lastSavedMatch = 'Q42'")

    // Manual Fill from Cart still lets operator deliberately pick stale Q41.
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q41',
      pendingCount: 0
    })})`)
    await h.el('fill-from-cart').dispatchEventAsync('click')
    assert.equal(h.el('match').value, 'Q41')

    // Clear field to verify replay & forward auto-fill directly from empty #match.
    h.el('match').value = ''
    h.run("lastAutoFilledMatch = ''; matchManuallyEdited = false")

    // Unsafe integer activeMatchReplay (1e30) is ignored for hint and replay override.
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchReplay: 1e30,
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, '')
    assert.equal(h.el('cart-hint-text').textContent, 'Cart active: 2026 TXHOU · Q42')

    // Same match Q42 with activeMatchReplay: 1 shows Replay 1 hint and auto-fills cleanly.
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchSource: 'ds_fms',
      activeMatchReplay: 1,
      pendingCount: 0
    })})`)
    assert.equal(h.el('cart-hint-text').textContent, 'Cart active: 2026 TXHOU · Q42 · DS FMS · Replay 1')
    assert.equal(h.el('match').value, 'Q42')

    // After saving replay 1 of Q42, staying on Q42 Replay 1 does not loop-refill; Replay 2 does.
    h.run("draft = { id: 'pending-rank-2' }")
    h.el('save-plain').dispatchEvent('click')
    await flushMicrotasks(30)
    assert.equal(h.run('lastSavedReplay'), 1)
    assert.equal(h.store.get('recorder-last-event'), 'TXHOU')
    assert.equal(h.store.get('recorder-last-replay'), '1')
    assert.equal(h.el('match').value, '')
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchReplay: 1,
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, '')
    assert.equal(h.el('cart-hint-text').textContent, 'Cart active: 2026 TXHOU · Q42 · Replay 1')
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchReplay: 2,
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, 'Q42')
    assert.equal(h.el('cart-hint-text').textContent, 'Cart active: 2026 TXHOU · Q42 · Replay 2')

    // Replay 2 -> Replay 1 downgrade after saving Replay 2 stays suppressed.
    h.run("draft = { id: 'pending-rank-r2' }")
    h.el('save-plain').dispatchEvent('click')
    await flushMicrotasks(30)
    assert.equal(h.run('lastSavedReplay'), 2)
    assert.equal(h.store.get('recorder-last-replay'), '2')
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchReplay: 1,
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, '')

    // Same-rank Qual 42 replay tracking against saved Q42 (Replay 1 suppressed vs 2, Replay 3 advances).
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Qual 42',
      activeMatchReplay: 3,
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, 'Qual 42')
    h.run("draft = { id: 'pending-rank-qual42' }")
    h.el('match').value = 'Q42'
    h.el('save-plain').dispatchEvent('click')
    await flushMicrotasks(30)
    assert.equal(h.run('lastSavedReplay'), 3)
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Qual 42',
      activeMatchReplay: 3,
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, '')

    // Non-ds_fms source and non-positive replay add no hint clutter.
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q43',
      activeMatchSource: 'manual',
      activeMatchReplay: 0,
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, 'Q43')
    assert.equal(h.el('cart-hint-text').textContent, 'Cart active: 2026 TXHOU · Q43')

    // Forward cross-type E1 advances past Q42.
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'E1',
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, 'E1')

    // Finals F2 blocks stale F1, E13, and Q99; F1 <-> E14 replay tracking works seamlessly.
    h.run("draft = { id: 'pending-rank-f2' }")
    h.el('match').value = 'F2'
    h.el('save-plain').dispatchEvent('click')
    await flushMicrotasks(30)
    for (const stale of ['F1', 'E13', 'E14', 'Q99']) {
      h.run(`renderCartStatus(${JSON.stringify({
        configured: true,
        connected: true,
        activeEventCode: 'TXHOU',
        activeEventYear: 2026,
        activeMatchLabel: stale,
        pendingCount: 0
      })})`)
      assert.equal(h.el('match').value, '', `Expected stale ${stale} not to auto-fill after F2`)
    }
    h.run("draft = { id: 'pending-rank-f1' }")
    h.el('match').value = 'F1'
    h.el('save-plain').dispatchEvent('click')
    await flushMicrotasks(30)
    assert.equal(h.run('lastSavedReplay'), 0)
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'E14',
      activeMatchReplay: 1,
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, 'F1')
    h.run("draft = { id: 'pending-rank-f1-r1' }")
    h.el('save-plain').dispatchEvent('click')
    await flushMicrotasks(30)
    assert.equal(h.run('lastSavedReplay'), 1)
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'E14',
      activeMatchReplay: 1,
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, '')
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'E14',
      activeMatchReplay: 2,
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, 'F1')

    // Cross-type P10 -> Q1 advances; Q5 -> P12 is regressive and does not auto-fill.
    h.run("draft = { id: 'pending-rank-p10' }")
    h.el('match').value = 'P10'
    h.el('save-plain').dispatchEvent('click')
    await flushMicrotasks(30)
    assert.equal(h.el('match').value, '')
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q1',
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, 'Q1')

    h.run("draft = { id: 'pending-rank-q5' }")
    h.el('match').value = 'Q5'
    h.el('save-plain').dispatchEvent('click')
    await flushMicrotasks(30)
    assert.equal(h.el('match').value, '')
    h.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'P12',
      pendingCount: 0
    })})`)
    assert.equal(h.el('match').value, '')
    assert.equal(h.el('fill-from-cart').hidden, false)
  })

  test('save() snapshots cartState before await, persists replay across reload, and scopes guards per event/year', async () => {
    // In-flight save() race: cartState advances from Q42 (no replay) to Q42 Replay 1 during publish.
    let resolvePublish
    const hRace = createHarness({
      localStorage: { 'robonauts-pending-recording': 'pending-race-1' },
      fetch: async path => {
        if (path === '/api/library') return makeJsonResponse(200, [])
        if (path === '/api/cart/status') return makeJsonResponse(200, { configured: false })
        if (path.startsWith('/api/pending')) return makeJsonResponse(200, { available: true })
        if (path.startsWith('/api/publish')) {
          return await new Promise(resolve => {
            resolvePublish = () => resolve(makeJsonResponse(200, {
              location: 'Match Footage',
              event: '2026_TXHOU',
              duration: 135.0
            }))
          })
        }
        return makeJsonResponse(200, '')
      }
    })
    await flushMicrotasks()
    hRace.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchReplay: null,
      pendingCount: 0
    })})`)
    await hRace.el('fill-from-cart').dispatchEventAsync('click')
    hRace.el('save-plain').dispatchEvent('click')
    assert.equal(hRace.run('saving'), true)

    // Mid-publish poll updates cartState to Q42 Replay 1.
    hRace.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchReplay: 1,
      pendingCount: 0
    })})`)
    resolvePublish()
    await flushMicrotasks(30)
    assert.equal(hRace.run('lastSavedReplay'), 0)
    assert.equal(hRace.store.get('recorder-last-replay'), '0')

    // Subsequent status render with Q42 Replay 1 auto-fills Q42 because Replay 1 arrived after save started.
    hRace.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchReplay: 1,
      pendingCount: 0
    })})`)
    assert.equal(hRace.el('match').value, 'Q42')

    // Disconnected cartState with stale activeMatchReplay must NOT poison lastSavedReplay.
    hRace.run("draft = { id: 'pending-race-offline' }")
    hRace.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: false,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchReplay: 2,
      pendingCount: 0
    })})`)
    hRace.el('match').value = 'Q42'
    hRace.el('save-plain').dispatchEvent('click')
    resolvePublish()
    await flushMicrotasks(30)
    assert.equal(hRace.run('lastSavedReplay'), 0)
    assert.equal(hRace.store.get('recorder-last-replay'), '0')

    // Reload with persisted recorder-last-replay suppresses Replay 1 and fills Replay 2.
    const hReload = createHarness({
      localStorage: {
        'recorder-last-match': 'Q42',
        'recorder-last-event': 'TXHOU',
        'recorder-last-year': '2026',
        'recorder-last-replay': '1'
      }
    })
    await flushMicrotasks()
    assert.equal(hReload.run('lastSavedReplay'), 1)
    hReload.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchReplay: 1,
      pendingCount: 0
    })})`)
    assert.equal(hReload.el('match').value, '')
    hReload.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchReplay: 2,
      pendingCount: 0
    })})`)
    assert.equal(hReload.el('match').value, 'Q42')

    // Event transition TXHOU Q78 -> TXAUS Q1 auto-fills Q1 without wiping lastSavedReplay on sight.
    const hEventSwitch = createHarness({
      localStorage: {
        'recorder-last-match': 'Q78',
        'recorder-last-event': 'TXHOU',
        'recorder-last-year': '2026',
        'recorder-last-replay': '1'
      }
    })
    await flushMicrotasks()
    hEventSwitch.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXAUS',
      activeEventYear: 2026,
      activeMatchLabel: 'Q1',
      pendingCount: 0
    })})`)
    assert.equal(hEventSwitch.el('match').value, 'Q1')
    assert.equal(hEventSwitch.run('lastSavedReplay'), 1)
    assert.equal(hEventSwitch.store.get('recorder-last-replay'), '1')

    // Momentarily polling TXAUS while TXHOU Q42 Replay 1 is saved does not wipe replay suppression.
    const hTransient = createHarness({
      localStorage: {
        'recorder-last-match': 'Q42',
        'recorder-last-event': 'TXHOU',
        'recorder-last-year': '2026',
        'recorder-last-replay': '1'
      }
    })
    await flushMicrotasks()
    hTransient.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXAUS',
      activeEventYear: 2026,
      activeMatchLabel: 'Q1',
      pendingCount: 0
    })})`)
    assert.equal(hTransient.el('match').value, 'Q1')
    assert.equal(hTransient.run('lastSavedReplay'), 1)
    assert.equal(hTransient.store.get('recorder-last-replay'), '1')
    hTransient.el('match').value = ''
    hTransient.run("lastAutoFilledMatch = ''; matchManuallyEdited = false")
    hTransient.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchReplay: 1,
      pendingCount: 0
    })})`)
    assert.equal(hTransient.el('match').value, '')

    // Year transition TXHOU 2025 Q78 -> TXHOU 2026 Q1 also auto-fills Q1 without wiping lastSavedReplay.
    const hYearSwitch = createHarness({
      localStorage: {
        'recorder-last-match': 'Q78',
        'recorder-last-event': 'TXHOU',
        'recorder-last-year': '2025',
        'recorder-last-replay': '1'
      }
    })
    await flushMicrotasks()
    hYearSwitch.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q1',
      pendingCount: 0
    })})`)
    assert.equal(hYearSwitch.el('match').value, 'Q1')
    assert.equal(hYearSwitch.run('lastSavedReplay'), 1)

    // Free-text #event ('Houston District') while Cart reports TXHOU keeps guards and replay tracking intact.
    const hFreeText = createHarness({
      localStorage: { 'robonauts-pending-recording': 'pending-freetext-1' }
    })
    await flushMicrotasks()
    hFreeText.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchReplay: null,
      pendingCount: 0
    })})`)
    hFreeText.el('event').value = 'Houston District'
    hFreeText.el('event').dispatchEvent('input')
    hFreeText.el('year').value = '2026'
    hFreeText.el('match').value = 'Q42'
    hFreeText.el('save-plain').dispatchEvent('click')
    await flushMicrotasks(30)
    assert.equal(hFreeText.run('lastSavedEvent'), '')
    assert.equal(hFreeText.store.get('recorder-last-event'), '')
    assert.equal(hFreeText.run('lastSavedReplay'), 0)
    // Staying on 2026 TXHOU Q42 must NOT loop-refill.
    hFreeText.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchReplay: null,
      pendingCount: 0
    })})`)
    assert.equal(hFreeText.el('match').value, '')
    // Stale 2026 TXHOU Q41 must NOT regress backwards.
    hFreeText.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q41',
      pendingCount: 0
    })})`)
    assert.equal(hFreeText.el('match').value, '')
    // Replay 1 on 2026 TXHOU Q42 auto-fills cleanly, and saving it records lastSavedReplay = 1.
    hFreeText.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchReplay: 1,
      pendingCount: 0
    })})`)
    assert.equal(hFreeText.el('match').value, 'Q42')
    hFreeText.run("draft = { id: 'pending-freetext-2' }")
    hFreeText.el('save-plain').dispatchEvent('click')
    await flushMicrotasks(30)
    assert.equal(hFreeText.run('lastSavedReplay'), 1)
    assert.equal(hFreeText.store.get('recorder-last-replay'), '1')
    hFreeText.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q42',
      activeMatchReplay: 1,
      pendingCount: 0
    })})`)
    assert.equal(hFreeText.el('match').value, '')

    // Backwards-compatibility: legacy localStorage with only recorder-last-match still blocks regression.
    const hLegacy = createHarness({
      localStorage: { 'recorder-last-match': 'Q42' }
    })
    await flushMicrotasks()
    hLegacy.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q41',
      pendingCount: 0
    })})`)
    assert.equal(hLegacy.el('match').value, '')
  })

  test('save() forwards eventCode, notes Deprioritized Footage, resets matchManuallyEdited, and disables controls while saving', async () => {
    // save(true) after #fill-from-cart includes eventCode: 'TXHOU' in POST body.
    const hTitle = createHarness({
      localStorage: { 'robonauts-pending-recording': 'pending-title-1' }
    })
    await flushMicrotasks()
    hTitle.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q17',
      pendingCount: 0
    })})`)
    await hTitle.el('fill-from-cart').dispatchEventAsync('click')
    await hTitle.el('generate').dispatchEventAsync('click')
    hTitle.el('match-form').dispatchEvent('submit')
    await flushMicrotasks(30)
    assert.equal(hTitle.run('saving'), false)

    const titlePublish = hTitle.fetchCalls.find(call => call.path.startsWith('/api/publish'))
    assert.ok(titlePublish, 'Expected POST /api/publish call for save(true)')
    assert.equal(titlePublish.init.method, 'POST')
    const titleBody = JSON.parse(titlePublish.init.body)
    assert.equal(titleBody.eventCode, 'TXHOU')
    assert.equal(titleBody.event, 'TXHOU')
    assert.equal(titleBody.year, '2026')
    assert.equal(titleBody.match, 'Q17')
    assert.match(titleBody.card, /^data:image\/png;base64,/)

    // save(false) returning Deprioritized Footage appends local note, resets matchManuallyEdited,
    // and disables #fill-from-cart and #match-next while saving === true.
    let resolvePublish
    const publishCalls = []
    const hPlain = createHarness({
      localStorage: { 'robonauts-pending-recording': 'pending-plain-1' },
      fetch: async (path, init) => {
        if (path === '/api/library') return makeJsonResponse(200, [])
        if (path === '/api/cart/status') return makeJsonResponse(200, { configured: false })
        if (path.startsWith('/api/pending')) return makeJsonResponse(200, { available: true })
        if (path.startsWith('/api/publish')) {
          publishCalls.push({ path, init })
          return await new Promise(resolve => {
            resolvePublish = () => resolve(makeJsonResponse(200, {
              location: 'Deprioritized Footage',
              event: '2026_TXHOU',
              duration: 42.5
            }))
          })
        }
        return makeJsonResponse(200, '')
      }
    })
    await flushMicrotasks()
    hPlain.run(`renderCartStatus(${JSON.stringify({
      configured: true,
      connected: true,
      activeEventCode: 'TXHOU',
      activeEventYear: 2026,
      activeMatchLabel: 'Q19',
      pendingCount: 0
    })})`)
    hPlain.el('event').value = 'TXHOU'
    hPlain.el('year').value = '2026'
    hPlain.el('match').value = 'Q12'
    hPlain.el('match').dispatchEvent('input')
    assert.equal(hPlain.run('matchManuallyEdited'), true)

    hPlain.el('save-plain').dispatchEvent('click')
    assert.equal(hPlain.run('saving'), true)
    assert.equal(hPlain.el('fill-from-cart').disabled, true)
    assert.equal(hPlain.el('match-next').disabled, true)

    // Guards inside click handlers also ignore clicks while saving === true.
    await hPlain.el('fill-from-cart').dispatchEventAsync('click')
    hPlain.el('match-next').dispatchEvent('click')
    assert.equal(hPlain.el('match').value, 'Q12')

    resolvePublish()
    await flushMicrotasks(30)
    assert.equal(hPlain.run('saving'), false)
    assert.equal(hPlain.el('fill-from-cart').disabled, false)
    assert.equal(hPlain.el('match-next').disabled, false)
    assert.equal(hPlain.run('matchManuallyEdited'), false)
    assert.equal(hPlain.el('match').value, '')
    assert.equal(publishCalls.length, 1)
    assert.equal('card' in JSON.parse(publishCalls[0].init.body), false)
    assert.match(hPlain.el('status').textContent, /\(saved locally — not auto-pushed to Cart\)$/)
  })

  // 6. Defensive request()
  test('request() handles HTML 502, JSON 507 error payload, HTML 200 body, and empty 200 body', async () => {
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

    h.setFetch(async () => makeJsonResponse(200, '<html>200 OK</html>'))
    await assert.rejects(
      () => h.run("request('/api/html')"),
      err => {
        assert.ok(err instanceof VmError)
        assert.ok(!(err instanceof VmSyntaxError))
        assert.equal(err.message, 'Invalid JSON response (HTTP 200)')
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

    const cartHintRule = /#cart-hint\s*\{([^}]*)\}/.exec(styleCss)
    assert.ok(cartHintRule, 'Expected #cart-hint rule in style.css')
    assert.match(cartHintRule[1], /flex-wrap\s*:\s*wrap\b/)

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
    const matchLabel = /<label\b[^>]*\bfor="match"[^>]*>([\s\S]*?)<\/label>/i.exec(indexHtml)
    assert.ok(matchLabel, 'Expected <label for="match"> in index.html')
    assert.doesNotMatch(matchLabel[1], /\bid="match-next"/)

    const htmlIds = new Set(Array.from(indexHtml.matchAll(/\bid="([^"]+)"/g), match => match[1]))
    const referencedIds = Array.from(appSource.matchAll(/\bbyId\(\s*(['"])([^'"]+)\1\s*\)/g), match => match[2])
    assert.ok(referencedIds.length > 0, 'Expected literal byId(...) references in app.js')
    for (const id of referencedIds) {
      assert.ok(htmlIds.has(id), `Expected id="${id}" from byId('${id}') in recorder/index.html`)
    }

    assert.doesNotMatch(appSource, /^\s*import\b/m)
    assert.doesNotMatch(appSource, /^\s*export\b/m)
  })

  for (const { name, fn } of tests) {
    await fn()
    console.log(`  ok - ${name}`)
  }
  console.log(`Passed: ${tests.length} field-recorder UX unit tests.`)
}

await runTests()
