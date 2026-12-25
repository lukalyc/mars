const byId = id => document.getElementById(id)
const preview = byId('preview')
const videoInput = byId('video-input')
const audioInput = byId('audio-input')
const form = byId('match-form')
const card = byId('title-card')
const error = byId('error')
const status = byId('status')
const start = byId('start')
const stop = byId('stop')
const connect = byId('connect')
const detectAudio = byId('detect-audio')
const finish = byId('finish')
const cartStatusEl = byId('cart-status')
const cartSyncButton = byId('cart-sync')
const cartHintEl = byId('cart-hint')
const cartHintTextEl = byId('cart-hint-text')
const fillFromCartButton = byId('fill-from-cart')
let stream
let active
let draft
let saving = false
let connecting = false
let generated = false
let selectedAudio = ''
let elapsedTimer
let wakeLock
let cartState = null
let cartEventCode = ''
const pendingKey = 'robonauts-pending-recording'

function sayError(message) {
  error.textContent = message
  error.hidden = !message
}

async function request(path, options) {
  const response = await fetch(path, options)
  const result = await response.json()
  if (!response.ok) throw new Error(result.error)
  return result
}

function hasVideo() {
  return stream?.getVideoTracks().some(track => track.readyState === 'live')
}

function updateControls() {
  const capturing = Boolean(active)
  const connected = hasVideo()
  const busy = saving || connecting
  byId('settings-tab').disabled = capturing || busy || Boolean(draft)
  byId('elapsed').classList.toggle('recording', capturing && active.recorder.state === 'recording')
  start.hidden = capturing
  stop.hidden = !capturing
  stop.disabled = capturing && active.recorder.state !== 'recording'
  start.disabled = !connected || !stream?.getAudioTracks().some(track => track.readyState === 'live') || Boolean(draft) || busy
  connect.disabled = capturing || busy
  videoInput.disabled = audioInput.disabled = detectAudio.disabled = byId('apply').disabled = capturing || busy || !connected
  finish.hidden = !draft
  for (const button of finish.querySelectorAll('button')) button.disabled = saving
  byId('save-title').disabled ||= !generated
}

function showElapsed(seconds) {
  const min = String(Math.floor(seconds / 60)).padStart(2, '0')
  const sec = String(Math.floor(seconds % 60)).padStart(2, '0')
  byId('elapsed').textContent = min + ':' + sec
}

async function keepScreenAwake() {
  if (!active || document.hidden || !navigator.wakeLock || (wakeLock && !wakeLock.released)) return
  const session = active
  try {
    const lock = await navigator.wakeLock.request('screen')
    if (active === session && session.recorder.state === 'recording') wakeLock = lock
    else await lock.release()
  } catch {
    // Some browsers or battery modes can deny screen wake lock.
  }
}

function addOptions(select, devices, current, optional) {
  const options = optional ? [new Option('No audio', '')] : []
  for (const device of devices) {
    if (device.deviceId) options.push(new Option(device.label || 'Capture input', device.deviceId))
  }
  select.replaceChildren(...options)
  if (options.some(option => option.value === current)) select.value = current
}

async function connectCamera(videoId, audioId = '') {
  sayError('')
  connecting = true
  updateControls()
  try {
    if (!navigator.mediaDevices?.getUserMedia) throw new Error('Open the recorder in Edge or Chrome at its local address.')
    stream?.getTracks().forEach(track => track.stop())
    stream = null
    preview.srcObject = null
    preview.hidden = true
    byId('waiting').hidden = false
    byId('signal').textContent = 'Camera disconnected'
    const video = { width: { ideal: 3840 }, height: { ideal: 2160 }, frameRate: { ideal: 60, max: 60 } }
    if (videoId) video.deviceId = { exact: videoId }
    stream = await navigator.mediaDevices.getUserMedia({
      video,
      audio: audioId ? { deviceId: { exact: audioId }, echoCancellation: false, noiseSuppression: false, autoGainControl: false } : false
    })
    preview.srcObject = stream
    preview.hidden = false
    byId('waiting').hidden = true
    const track = stream.getVideoTracks()[0]
    const settings = track.getSettings()
    const format = [
      settings.width && settings.height ? settings.width + ' × ' + settings.height : '',
      settings.frameRate ? Math.round(settings.frameRate) + ' fps' : ''
    ].filter(Boolean).join(' · ')
    const devices = await navigator.mediaDevices.enumerateDevices()
    const label = devices.find(device => device.deviceId === settings.deviceId)?.label || track.label
    byId('signal').textContent = [label, format].filter(Boolean).join(' · ')
    track.addEventListener('ended', () => {
      byId('signal').textContent = 'Camera disconnected'
      preview.hidden = true
      byId('waiting').hidden = false
      if (active?.recorder.state === 'recording') active.recorder.stop()
      updateControls()
    })
    for (const audioTrack of stream.getAudioTracks()) {
      audioTrack.addEventListener('ended', () => {
        sayError('The capture audio disconnected.')
        if (active?.recorder.state === 'recording') active.recorder.stop()
        updateControls()
      })
    }
    addOptions(videoInput, devices.filter(device => device.kind === 'videoinput'), settings.deviceId, false)
    addOptions(audioInput, devices.filter(device => device.kind === 'audioinput'), audioId, true)
    selectedAudio = audioId
    connect.textContent = 'Reconnect camera'
    if (draft) status.textContent = 'Recording stopped. Save the footage below.'
    else if (!audioId) status.textContent = 'Select capture-card audio under Capture settings to start recording.'
    else if (settings.width < 3840 || settings.height < 2160 || settings.frameRate < 59) {
      status.textContent = 'Ready with audio. The capture card negotiated a lower mode than 4K60.'
    } else status.textContent = 'Ready to record with audio.'
  } catch (cause) {
    sayError(cause.name === 'NotAllowedError' ? 'Allow camera access in Edge and Windows privacy settings.' : cause.message)
  } finally {
    connecting = false
    updateControls()
  }
}

function upload(session, fragment) {
  if (!fragment.size) return
  session.chain = session.chain.then(async () => {
    if (session.failure) return
    const result = await request('/api/chunk?id=' + session.id + '&offset=' + session.bytes, {
      method: 'POST', body: fragment, signal: AbortSignal.timeout(20000)
    })
    session.bytes = result.bytes
  }).catch(cause => {
    session.failure ||= cause
    if (session.recorder.state === 'recording') session.recorder.stop()
  })
}

start.addEventListener('click', async () => {
  sayError('')
  saving = true
  updateControls()
  try {
    const mimeType = ['video/mp4;codecs=avc1.640034,mp4a.40.2', 'video/webm;codecs=vp8,opus', 'video/webm'].find(type => MediaRecorder.isTypeSupported(type))
    if (!mimeType) throw new Error('Open the recorder in Microsoft Edge or Chrome.')
    const settings = stream.getVideoTracks()[0].getSettings()
    const videoBitsPerSecond = settings.width >= 3840 ? 45_000_000 : 16_000_000
    const recorder = new MediaRecorder(stream, { mimeType, videoBitsPerSecond, audioBitsPerSecond: 192_000 })
    const { id } = await request('/api/start', { method: 'POST' })
    const session = { id, recorder, chain: Promise.resolve(), bytes: 0, started: performance.now() }
    recorder.addEventListener('dataavailable', event => upload(session, event.data))
    recorder.addEventListener('error', () => { session.failure ||= new Error('The recorder stopped unexpectedly.') })
    recorder.addEventListener('stop', async () => {
      x3.stop(session)
      clearInterval(elapsedTimer)
      wakeLock?.release().catch(() => {})
      wakeLock = undefined
      showElapsed((performance.now() - session.started) / 1000)
      status.textContent = 'Finishing recording…'
      updateControls()
      await session.chain
      active = null
      if (session.failure) {
        const suffix = session.bytes > 0 && !/pending/i.test(session.failure.message)
          ? ' Any captured data is in the Pending folder.'
          : ''
        sayError(session.failure.message + suffix)
      }
      if (session.bytes) {
        draft = session
        localStorage.setItem(pendingKey, session.id)
        if (!session.failure) byId('match').focus()
      }
      if (draft) {
        status.textContent = session.failure
          ? 'Capture stopped early. Save captured footage or check Pending.'
          : 'Generate a title card or save without one.'
      } else {
        status.textContent = hasVideo() ? 'Ready to record again.' : 'Reconnect the camera to record again.'
      }
      updateControls()
    })
    recorder.start(1000)
    active = session
    x3.start(session)
    keepScreenAwake()
    showElapsed(0)
    elapsedTimer = setInterval(() => showElapsed((performance.now() - session.started) / 1000), 250)
    status.textContent = 'Recording to this tablet.'
  } catch (cause) {
    sayError(cause.message)
  } finally {
    saving = false
    updateControls()
  }
})

stop.addEventListener('click', () => {
  if (active?.recorder.state === 'recording') {
    active.recorder.stop()
    x3.stop(active)
  }
  updateControls()
})
connect.addEventListener('click', () => {
  const connected = hasVideo()
  connectCamera(connected ? videoInput.value : undefined, connected ? selectedAudio : undefined)
})
byId('apply').addEventListener('click', () => connectCamera(videoInput.value, audioInput.value))
detectAudio.addEventListener('click', async () => {
  saving = true
  updateControls()
  sayError('')
  let probe
  try {
    probe = await navigator.mediaDevices.getUserMedia({ audio: true, video: false })
    const devices = await navigator.mediaDevices.enumerateDevices()
    addOptions(audioInput, devices.filter(device => device.kind === 'audioinput'), selectedAudio, true)
    status.textContent = 'Select the capture card’s audio input, then tap Use selected inputs.'
  } catch {
    sayError('Allow microphone access in Edge and Windows privacy settings to list audio inputs.')
  } finally {
    probe?.getTracks().forEach(track => track.stop())
    saving = false
    updateControls()
  }
})

function metadata() {
  byId('event').value = byId('event').value.trim()
  byId('match').value = byId('match').value.trim()
  if (!form.reportValidity()) return
  const payload = { event: byId('event').value, year: byId('year').value, match: byId('match').value, view: byId('view').value }
  if (cartEventCode) payload.eventCode = cartEventCode
  return payload
}

async function drawCard(details) {
  const logo = byId('team-logo')
  const stars = new Image()
  stars.src = '/robot-stars.svg'
  await Promise.all([logo.decode(), stars.decode()])
  const context = card.getContext('2d')
  context.setTransform(2, 0, 0, 2, 0, 0)
  context.fillStyle = '#000'
  context.fillRect(0, 0, 1920, 1080)
  context.drawImage(stars, 0, -60, 1920, 1200)
  const scale = Math.min(510 / logo.naturalWidth, 430 / logo.naturalHeight)
  const w = logo.naturalWidth * scale
  const h = logo.naturalHeight * scale
  context.drawImage(logo, 960 - w / 2, 330 - h / 2, w, h)
  context.textAlign = 'center'
  context.fillStyle = '#fff'
  context.font = '76px Arial'
  context.fillText(details.year + ' · ' + details.event, 960, 647, 1630)
  context.fillStyle = '#f6b511'
  context.font = '106px Arial'
  context.fillText('Match ' + details.match, 960, 780, 1630)
  context.font = '54px Arial'
  context.fillStyle = '#fff'
  context.fillText(details.view, 960, 881, 1550)
  card.hidden = false
}

byId('generate').addEventListener('click', async () => {
  const details = metadata()
  if (!details) return
  try {
    await drawCard(details)
    generated = Object.entries(details).every(([field, value]) => byId(field).value === value)
    card.hidden = !generated
    updateControls()
  } catch (cause) {
    sayError('Could not generate the title card. ' + cause.message)
  }
})

form.addEventListener('input', () => {
  generated = false
  card.hidden = true
  updateControls()
})

async function save(withCard) {
  const details = metadata()
  if (!details || !draft || saving) return
  if (withCard) details.card = card.toDataURL('image/png')
  saving = true
  updateControls()
  sayError('')
  status.textContent = 'Preparing the MP4…'
  try {
    const result = await request('/api/publish?id=' + draft.id, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(details)
    })
    draft = null
    localStorage.removeItem(pendingKey)
    generated = false
    card.hidden = true
    localStorage.setItem('recorder-view', details.view)
    byId('match').value = ''
    status.textContent = 'Saved to ' + result.location + ' / ' + result.event + ' · ' + result.duration.toFixed(1) + ' seconds of footage.'
    await loadEventSuggestions()
    loadCartStatus().catch(() => {})
  } catch (cause) {
    sayError(cause.message)
    status.textContent = 'Footage is pending. Try saving again.'
  } finally {
    saving = false
    updateControls()
  }
}

form.addEventListener('submit', event => {
  event.preventDefault()
  if (generated) save(true)
})
byId('save-plain').addEventListener('click', () => save(false))

async function loadEventSuggestions() {
  const groups = await request('/api/library')
  if (!groups.length) return
  const events = new Set(groups.map(group => group.event.replace(/^[1-9][0-9]{3}(?:_| - )/, '')))
  byId('events').replaceChildren(...Array.from(events, event => new Option(event)))
}

function renderCartStatus(state) {
  cartState = state
  if (!state?.configured) {
    cartStatusEl.dataset.state = 'disabled'
    cartStatusEl.textContent = 'Cart sync off'
    cartSyncButton.hidden = true
    cartHintEl.hidden = true
    return
  }
  const pending = Number(state.pendingCount || 0)
  if (state.syncing) {
    cartStatusEl.dataset.state = 'syncing'
    cartStatusEl.textContent = pending ? 'Syncing ' + pending + '…' : 'Syncing to Cart…'
    cartSyncButton.hidden = false
    cartSyncButton.disabled = true
  } else if (state.lastError && state.lastError !== 'Cart Hub unreachable') {
    cartStatusEl.dataset.state = 'error'
    cartStatusEl.textContent = pending ? 'Cart error · ' + pending + ' pending' : 'Cart sync error'
    cartStatusEl.title = state.lastError
    cartSyncButton.hidden = false
    cartSyncButton.disabled = !state.connected
  } else if (state.connected) {
    cartStatusEl.dataset.state = 'connected'
    cartStatusEl.textContent = pending ? 'Cart online · ' + pending + ' pending' : 'Cart online'
    cartStatusEl.title = state.cartUrl || ''
    cartSyncButton.hidden = false
    cartSyncButton.disabled = false
  } else {
    cartStatusEl.dataset.state = 'offline'
    cartStatusEl.textContent = pending ? 'Cart offline · ' + pending + ' pending' : 'Cart offline'
    cartStatusEl.title = state.cartUrl || ''
    cartSyncButton.hidden = pending === 0
    cartSyncButton.disabled = true
  }

  const activeParts = [
    [state.activeEventYear, state.activeEventCode].filter(Boolean).join(' '),
    state.activeMatchLabel || ''
  ].filter(Boolean)
  if (state.connected && activeParts.length) {
    cartHintTextEl.textContent = 'Cart active: ' + activeParts.join(' · ')
    cartHintEl.hidden = false
  } else {
    cartHintEl.hidden = true
  }
}

async function loadCartStatus() {
  const state = await request('/api/cart/status')
  renderCartStatus(state)
}

cartSyncButton.addEventListener('click', async () => {
  cartSyncButton.disabled = true
  sayError('')
  try {
    const state = await request('/api/cart/sync', { method: 'POST' })
    renderCartStatus(state)
    if (state.lastError && state.lastError !== 'Cart Hub unreachable') sayError(state.lastError)
  } catch (cause) {
    sayError(cause.message)
  } finally {
    if (cartState) renderCartStatus(cartState)
  }
})

fillFromCartButton.addEventListener('click', () => {
  if (!cartState) return
  if (cartState.activeEventCode) {
    const eventInput = byId('event')
    if (!eventInput.value.trim() || eventInput.value.trim() === cartEventCode) {
      eventInput.value = cartState.activeEventCode
      localStorage.setItem('recorder-event', eventInput.value)
    }
    cartEventCode = cartState.activeEventCode
  }
  if (cartState.activeEventYear) {
    const yearInput = byId('year')
    yearInput.value = String(cartState.activeEventYear)
    localStorage.setItem('recorder-year', yearInput.value)
  }
  if (cartState.activeMatchLabel) {
    byId('match').value = cartState.activeMatchLabel
  }
  generated = false
  card.hidden = true
  updateControls()
})

window.addEventListener('beforeunload', event => {
  if (active || draft || saving) event.preventDefault()
})
document.addEventListener('visibilitychange', keepScreenAwake)
for (const [field, fallback] of [['event', ''], ['year', String(new Date().getFullYear())]]) {
  const input = byId(field)
  const key = 'recorder-' + field
  input.value = localStorage.getItem(key) ?? fallback
  input.addEventListener('input', () => {
    localStorage.setItem(key, input.value)
    if (field === 'event') cartEventCode = ''
  })
}
byId('view').value = localStorage.getItem('recorder-view') || 'Field-side'
loadEventSuggestions().catch(cause => sayError(cause.message))
loadCartStatus().catch(() => {})
setInterval(() => {
  loadCartStatus().catch(() => {})
}, 3000)
const pendingId = localStorage.getItem(pendingKey)
if (pendingId) {
  request('/api/pending?id=' + encodeURIComponent(pendingId)).then(({ available }) => {
    if (available && !active && !draft) {
      draft = { id: pendingId }
      status.textContent = 'Recovered pending footage. Add match details and save it.'
      updateControls()
    }
  }).catch(cause => sayError(cause.message))
}


const settings = byId('settings-panel')
const settingsButton = byId('settings-tab')
x3.setSending(true)
settingsButton.addEventListener('click', () => {
  settings.hidden = !settings.hidden
  settingsButton.setAttribute('aria-expanded', String(!settings.hidden))
})
