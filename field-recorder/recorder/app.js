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
let eventManuallyEdited = false
let yearManuallyEdited = false
let lastAutoFilledYear = localStorage.getItem('recorder-year') === null ? String(new Date().getFullYear()) : ''
let matchManuallyEdited = false
let lastAutoFilledMatch = ''
let lastSavedMatch = (localStorage.getItem('recorder-last-match') || '').trim()
let lastSavedEvent = (localStorage.getItem('recorder-last-event') || '').trim()
let lastSavedYear = (localStorage.getItem('recorder-last-year') || '').trim()
let lastSavedReplay = readSavedReplay()
const pendingKey = 'robonauts-pending-recording'
const BUILTIN_MIC_RE = /microphone|built-?in|internal|realtek|array|headset|airpods|bluetooth|communications|webcam|integrated|laptop|\bmic\b|dmic|smart\s*sound|hands-?free/i
const CAPTURE_AUDIO_RE = /hdmi|capture|cam\s*link|elgato|magewell|aver|blackmagic|usb\s*video|macro\s*silicon|ugreen|genki|evga|razer\s*ripsaw|game\s*capture|digital\s*audio\s*interface/i

function findCaptureAudioDevice(videoDevice, audioDevices) {
  const candidates = (audioDevices || []).filter(device => {
    const id = device?.deviceId
    if (!id || !String(id).trim() || id === 'default' || id === 'communications') return false
    return !BUILTIN_MIC_RE.test(device.label || '')
  })
  if (videoDevice?.groupId && !BUILTIN_MIC_RE.test(videoDevice.label || '')) {
    const sameGroup = candidates.find(device => device.label?.trim() && device.groupId && device.groupId === videoDevice.groupId)
    if (sameGroup) return sameGroup
  }
  return candidates.find(device => CAPTURE_AUDIO_RE.test(device.label || '')) || null
}

function formatMatchLabel(label, seasonYear) {
  const trimmed = String(label || '').trim()
  if (!trimmed) return ''
  const yearNum = Number(seasonYear)
  if (Number.isFinite(yearNum) && yearNum > 0 && yearNum < 2023) return trimmed
  const finals = /^E(1[4-6])$/i.exec(trimmed)
  if (finals) return 'F' + (Number(finals[1]) - 13)
  return trimmed
}

function parseReplayCount(value) {
  return Number.isSafeInteger(value) && value > 0 ? value : 0
}

function readSavedReplay() {
  const raw = localStorage.getItem('recorder-last-replay')
  if (raw === null) return 0
  const trimmed = raw.trim()
  if (!/^\d+$/.test(trimmed)) return 0
  return parseReplayCount(Number(trimmed))
}

function parseMatchRank(label, seasonYear) {
  const text = String(label || '').trim()
  if (!text) return null
  const yearNum = Number(seasonYear)
  const isModernPlayoffs = !(Number.isFinite(yearNum) && yearNum > 0 && yearNum < 2023)
  if (isModernPlayoffs) {
    const finals = /^(?:finals?|f)\s*0*([1-3])$/i.exec(text)
    if (finals) return 2 * 1_000_000 + 13 + Number(finals[1])
  }
  const match = /^(practice|prac|p|qualifications?|quals?|qm|q|elims?|playoffs?|e)\s*0*([1-9]\d*)$/i.exec(text)
  if (!match) return null
  const prefix = match[1].toLowerCase()
  const type = prefix[0] === 'q' ? 1 : (prefix[0] === 'e' || prefix.startsWith('playoff')) ? 2 : 0
  const num = Number(match[2])
  if (!Number.isSafeInteger(num) || num >= 1_000_000) return null
  return type * 1_000_000 + num
}

function incrementMatchLabel(current, lastSaved, seasonYear) {
  const base = String(current || '').trim() || String(lastSaved || '').trim()
  if (!base) return 'Q1'
  if (/^F3$/i.test(base)) return 'F3'
  const match = /(.*?)(\d+)$/.exec(base)
  if (!match) return base
  const next = match[1] + String(Number(match[2]) + 1)
  return formatMatchLabel(next, seasonYear)
}

function sayError(message) {
  error.textContent = message
  error.hidden = !message
}

async function request(path, options) {
  const response = await fetch(path, options)
  const text = await response.text()
  const trimmed = text.trim()
  let result = null
  let parseFailed = false
  if (trimmed) {
    try { result = JSON.parse(trimmed) } catch { parseFailed = true }
  }
  if (!response.ok) throw new Error(result?.error || result?.detail || ('Request failed (HTTP ' + response.status + ')'))
  if (parseFailed) throw new Error('Invalid JSON response (HTTP ' + response.status + ')')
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
  start.disabled = !connected || Boolean(draft) || busy
  connect.disabled = capturing || busy
  videoInput.disabled = audioInput.disabled = detectAudio.disabled = byId('apply').disabled = capturing || busy || !connected
  fillFromCartButton.disabled = saving
  byId('match-next').disabled = saving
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

async function connectCamera(videoId, audioId) {
  sayError('')
  connecting = true
  updateControls()
  let attached = false
  try {
    if (!navigator.mediaDevices?.getUserMedia) throw new Error('Open the recorder in Edge or Chrome at its local address.')
    stream?.getTracks().forEach(track => track.stop())
    stream = null
    preview.srcObject = null
    preview.hidden = true
    byId('waiting').hidden = false
    byId('signal').textContent = 'Camera disconnected'
    const autoDetectAudio = audioId === undefined
    let resolvedAudioId = autoDetectAudio ? '' : audioId
    const video = { width: { ideal: 3840 }, height: { ideal: 2160 }, frameRate: { ideal: 60, max: 60 } }
    if (videoId) video.deviceId = { exact: videoId }
    stream = await navigator.mediaDevices.getUserMedia({
      video,
      audio: resolvedAudioId ? { deviceId: { exact: resolvedAudioId }, echoCancellation: false, noiseSuppression: false, autoGainControl: false } : false
    })
    let settings = stream.getVideoTracks()[0].getSettings()
    let devices = await navigator.mediaDevices.enumerateDevices()
    if (autoDetectAudio) {
      const matchedVideoDev = devices.find(device => device.kind === 'videoinput' && device.deviceId === settings.deviceId)
      const matchedAudio = findCaptureAudioDevice(matchedVideoDev, devices.filter(device => device.kind === 'audioinput'))
      if (matchedAudio) {
        const upgradeVideo = { width: { ideal: 3840 }, height: { ideal: 2160 }, frameRate: { ideal: 60, max: 60 } }
        if (settings.deviceId) upgradeVideo.deviceId = { exact: settings.deviceId }
        let upgraded = null
        try {
          upgraded = await navigator.mediaDevices.getUserMedia({
            video: upgradeVideo,
            audio: { deviceId: { exact: matchedAudio.deviceId }, echoCancellation: false, noiseSuppression: false, autoGainControl: false }
          })
        } catch {
          // Keep the video-only stream when capture audio is busy, denied, or unsupported.
          resolvedAudioId = ''
        }
        if (upgraded) {
          stream.getTracks().forEach(track => track.stop())
          stream = upgraded
          resolvedAudioId = matchedAudio.deviceId
          settings = stream.getVideoTracks()[0].getSettings()
          try {
            devices = await navigator.mediaDevices.enumerateDevices()
          } catch {
            // Keep the previously fetched device list so resolvedAudioId stays in sync with the live stream.
          }
        }
      }
    }
    preview.srcObject = stream
    preview.hidden = false
    attached = true
    byId('waiting').hidden = true
    const track = stream.getVideoTracks()[0]
    const format = [
      settings.width && settings.height ? settings.width + ' × ' + settings.height : '',
      settings.frameRate ? Math.round(settings.frameRate) + ' fps' : ''
    ].filter(Boolean).join(' · ')
    const label = devices.find(device => device.deviceId === settings.deviceId)?.label || track.label
    byId('signal').textContent = [label, format].filter(Boolean).join(' · ')
    track.addEventListener('ended', () => {
      if (stream?.getVideoTracks()[0] !== track) return
      byId('signal').textContent = 'Camera disconnected'
      preview.hidden = true
      byId('waiting').hidden = false
      if (active) {
        const suffix = active.bytes > 0 ? ' Save captured footage below.' : ''
        sayError('Camera disconnected — recording stopped.' + suffix)
        if (active.recorder.state === 'recording') active.recorder.stop()
      } else {
        connect.textContent = 'Enable camera'
        sayError('Camera disconnected. Reconnect the capture card and tap Enable camera.')
      }
      updateControls()
    })
    for (const audioTrack of stream.getAudioTracks()) {
      audioTrack.addEventListener('ended', () => {
        if (!stream?.getAudioTracks().includes(audioTrack)) return
        selectedAudio = ''
        if (!draft) {
          status.textContent = active
            ? 'Capture audio dropped — continuing video-only recording.'
            : 'Capture audio disconnected — recording will use video only.'
        }
        updateControls()
      })
    }
    addOptions(videoInput, devices.filter(device => device.kind === 'videoinput'), settings.deviceId, false)
    addOptions(audioInput, devices.filter(device => device.kind === 'audioinput'), resolvedAudioId, true)
    selectedAudio = resolvedAudioId
    connect.textContent = 'Reconnect camera'
    const liveAudio = stream.getAudioTracks().some(audioTrack => audioTrack.readyState === 'live')
    const lowerMode = settings.width < 3840 || settings.height < 2160 || settings.frameRate < 59
    if (draft) status.textContent = 'Recording stopped. Save the footage below.'
    else if (!liveAudio) {
      status.textContent = lowerMode
        ? 'Ready to record (video only). The capture card negotiated a lower mode than 4K60.'
        : 'Ready to record (video only).'
    } else if (lowerMode) {
      status.textContent = 'Ready to record (with capture audio). The capture card negotiated a lower mode than 4K60.'
    } else {
      status.textContent = 'Ready to record (with capture audio).'
    }
  } catch (cause) {
    if (!attached && stream) {
      stream.getTracks().forEach(track => track.stop())
      stream = null
      preview.srcObject = null
      preview.hidden = true
      byId('waiting').hidden = false
      byId('signal').textContent = 'Camera disconnected'
    }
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
    const hasAudio = stream.getAudioTracks().some(track => track.readyState === 'live')
    const candidates = hasAudio
      ? ['video/mp4;codecs=avc1.640034,mp4a.40.2', 'video/webm;codecs=vp8,opus', 'video/webm']
      : ['video/mp4;codecs=avc1.640034', 'video/mp4', 'video/webm;codecs=vp8', 'video/webm']
    const mimeType = candidates.find(type => MediaRecorder.isTypeSupported(type))
    if (!mimeType) throw new Error('Open the recorder in Microsoft Edge or Chrome.')
    const settings = stream.getVideoTracks()[0].getSettings()
    const videoBitsPerSecond = settings.width >= 3840 ? 45_000_000 : 16_000_000
    const recorderOptions = hasAudio
      ? { mimeType, videoBitsPerSecond, audioBitsPerSecond: 192_000 }
      : { mimeType, videoBitsPerSecond }
    const recordStream = !hasAudio && stream.getAudioTracks().length > 0
      ? new MediaStream(stream.getVideoTracks().filter(track => track.readyState === 'live'))
      : stream
    const recorder = new MediaRecorder(recordStream, recorderOptions)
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
    const audioInputs = devices.filter(device => device.kind === 'audioinput')
    const currentVideoDev = devices.find(device => device.kind === 'videoinput' && device.deviceId === videoInput.value)
    const matchedAudio = findCaptureAudioDevice(currentVideoDev, audioInputs)
    addOptions(audioInput, audioInputs, matchedAudio?.deviceId || '', true)
    status.textContent = matchedAudio
      ? 'Detected capture audio: ' + (matchedAudio.label || 'Capture input') + ' — tap Use selected inputs.'
      : 'No HDMI capture audio detected — laptop mics ignored. You can record video only.'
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
  if (cartEventCode && byId('event').value.trim().toLowerCase() === cartEventCode.toLowerCase()) payload.eventCode = cartEventCode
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
    generated = ['event', 'year', 'match', 'view'].every(field => byId(field).value === details[field])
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
  const cartSnapshot = cartState ? {
    connected: Boolean(cartState.connected),
    activeMatchLabel: cartState.activeMatchLabel,
    activeEventCode: cartState.activeEventCode,
    activeEventYear: cartState.activeEventYear,
    activeMatchReplay: cartState.activeMatchReplay
  } : null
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
    const savedMatch = details.match.trim()
    const savedEvent = String(details.eventCode || details.event || '').trim()
    const savedYear = String(details.year || '').trim()
    const cartEvent = String(cartSnapshot?.activeEventCode || '').trim()
    const cartYear = cartSnapshot?.activeEventYear ? String(cartSnapshot.activeEventYear).trim() : ''
    const snapshotDifferentEvent = Boolean(
      (cartEvent && savedEvent && cartEvent.toLowerCase() !== savedEvent.toLowerCase()) ||
      (cartYear && savedYear && cartYear !== savedYear)
    )
    const cartDisplay = cartSnapshot?.connected && cartSnapshot.activeMatchLabel
      ? formatMatchLabel(cartSnapshot.activeMatchLabel, cartSnapshot.activeEventYear)
      : ''
    const cartReplay = cartSnapshot?.connected ? parseReplayCount(cartSnapshot.activeMatchReplay) : 0
    const savedRank = parseMatchRank(savedMatch, savedYear)
    const cartRank = parseMatchRank(cartDisplay, cartSnapshot?.activeEventYear || savedYear)
    const matchesCart = Boolean(cartSnapshot?.connected && !snapshotDifferentEvent && cartDisplay && (
      cartDisplay.trim().toLowerCase() === savedMatch.toLowerCase() ||
      (savedRank !== null && cartRank !== null && savedRank === cartRank)
    ))
    lastSavedMatch = savedMatch
    lastSavedEvent = savedEvent
    lastSavedYear = savedYear
    lastSavedReplay = matchesCart ? cartReplay : 0
    localStorage.setItem('recorder-last-match', lastSavedMatch)
    localStorage.setItem('recorder-last-event', lastSavedEvent)
    localStorage.setItem('recorder-last-year', lastSavedYear)
    localStorage.setItem('recorder-last-replay', String(lastSavedReplay))
    byId('match').value = ''
    matchManuallyEdited = false
    lastAutoFilledMatch = ''
    const localNote = result.location === 'Deprioritized Footage' ? ' (saved locally — not auto-pushed to Cart)' : ''
    status.textContent = 'Saved to ' + result.location + ' / ' + result.event + ' · ' + result.duration.toFixed(1) + ' seconds of footage.' + localNote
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
    cartStatusEl.title = ''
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

  const displayMatch = state.activeMatchLabel ? formatMatchLabel(state.activeMatchLabel, state.activeEventYear) : ''
  const replayCount = parseReplayCount(state.activeMatchReplay)
  const activeParts = [
    [state.activeEventYear, state.activeEventCode].filter(Boolean).join(' '),
    displayMatch
  ].filter(Boolean)
  const metaParts = []
  if (displayMatch) {
    if (typeof state.activeMatchSource === 'string' && state.activeMatchSource.trim().toLowerCase() === 'ds_fms') {
      metaParts.push('DS FMS')
    }
    if (replayCount > 0) metaParts.push('Replay ' + replayCount)
  }
  const hasVisibleError = Boolean(state.lastError && state.lastError !== 'Cart Hub unreachable')
  if (hasVisibleError && !(state.connected && activeParts.length)) {
    cartHintTextEl.textContent = 'Cart error: ' + state.lastError
    fillFromCartButton.hidden = true
    cartHintEl.hidden = false
  } else if (state.connected && activeParts.length) {
    const activeLabel = activeParts.concat(metaParts).join(' · ')
    cartHintTextEl.textContent = hasVisibleError
      ? 'Cart active: ' + activeLabel + ' — Cart error: ' + state.lastError
      : 'Cart active: ' + activeLabel
    fillFromCartButton.hidden = false
    cartHintEl.hidden = false
  } else {
    cartHintEl.hidden = true
  }

  if (state.connected && !active && !draft && !saving) {
    const eventInput = byId('event')
    const currentEvent = eventInput.value.trim()
    const eventCanAutoFill = !eventManuallyEdited && (!currentEvent || (cartEventCode && currentEvent.toLowerCase() === cartEventCode.toLowerCase()))
    let eventSyncedFromCart = false
    if (state.activeEventCode && eventCanAutoFill) {
      eventInput.value = state.activeEventCode
      localStorage.setItem('recorder-event', eventInput.value)
      cartEventCode = state.activeEventCode
      eventSyncedFromCart = true
    } else if (!state.activeEventCode && !eventManuallyEdited && !currentEvent) {
      eventSyncedFromCart = true
    }
    if (state.activeEventYear && eventSyncedFromCart) {
      const yearInput = byId('year')
      const nextYear = String(state.activeEventYear)
      const currentYear = yearInput.value.trim()
      if (!yearManuallyEdited && (!currentYear || currentYear === lastAutoFilledYear)) {
        yearInput.value = nextYear
        localStorage.setItem('recorder-year', nextYear)
        lastAutoFilledYear = nextYear
      }
    }
    const cartEvent = String(state.activeEventCode || '').trim()
    const cartYear = state.activeEventYear ? String(state.activeEventYear).trim() : ''
    const isDifferentEvent = Boolean(
      (lastSavedEvent && cartEvent && lastSavedEvent.toLowerCase() !== cartEvent.toLowerCase()) ||
      (lastSavedYear && cartYear && lastSavedYear !== cartYear)
    )
    if (isDifferentEvent && lastSavedReplay !== 0) {
      lastSavedReplay = 0
      localStorage.setItem('recorder-last-replay', '0')
    }
    if (displayMatch) {
      const matchInput = byId('match')
      const currentMatch = matchInput.value.trim()
      const trimmedSavedMatch = lastSavedMatch.trim()
      const matchesLastSaved = Boolean(!isDifferentEvent && trimmedSavedMatch && displayMatch.trim().toLowerCase() === trimmedSavedMatch.toLowerCase())
      const cartRank = parseMatchRank(displayMatch, state.activeEventYear)
      const savedYearForRank = lastSavedYear || state.activeEventYear || byId('year').value
      const savedRank = !isDifferentEvent ? parseMatchRank(trimmedSavedMatch, savedYearForRank) : null
      const sameRank = !isDifferentEvent && cartRank !== null && savedRank !== null && cartRank === savedRank
      const isRegressive = !isDifferentEvent && cartRank !== null && savedRank !== null && cartRank < savedRank
      const isSameMatch = matchesLastSaved || sameRank
      const isNewReplay = isSameMatch && replayCount > lastSavedReplay
      const blockedByLastSaved = (isSameMatch && !isNewReplay) || isRegressive
      if (!blockedByLastSaved && !matchManuallyEdited && (!currentMatch || currentMatch === lastAutoFilledMatch)) {
        matchInput.value = displayMatch
        lastAutoFilledMatch = displayMatch
      }
    }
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
  if (!cartState || saving) return
  if (cartState.activeEventCode) {
    const eventInput = byId('event')
    eventInput.value = cartState.activeEventCode
    localStorage.setItem('recorder-event', eventInput.value)
    cartEventCode = cartState.activeEventCode
  }
  eventManuallyEdited = false
  if (cartState.activeEventYear) {
    const yearInput = byId('year')
    const nextYear = String(cartState.activeEventYear)
    yearInput.value = nextYear
    localStorage.setItem('recorder-year', nextYear)
    lastAutoFilledYear = nextYear
  }
  yearManuallyEdited = false
  const displayMatch = cartState.activeMatchLabel ? formatMatchLabel(cartState.activeMatchLabel, cartState.activeEventYear) : ''
  if (displayMatch) byId('match').value = displayMatch
  lastAutoFilledMatch = displayMatch
  matchManuallyEdited = false
  generated = false
  card.hidden = true
  updateControls()
})

byId('match').addEventListener('input', () => {
  matchManuallyEdited = true
})
byId('match-next').addEventListener('click', () => {
  if (saving) return
  byId('match').value = incrementMatchLabel(byId('match').value, lastSavedMatch, byId('year').value)
  matchManuallyEdited = true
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
    if (field === 'event') {
      cartEventCode = ''
      eventManuallyEdited = true
    }
    if (field === 'year') {
      lastAutoFilledYear = ''
      yearManuallyEdited = true
    }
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
