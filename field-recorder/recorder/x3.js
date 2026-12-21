// Experimental BLE transport. Protocol reference: github.com/samhaa/insta360-ble-api
const x3 = (() => {
  const badge = document.getElementById('x3-status')
  const message = document.getElementById('x3-message')
  const pair = document.getElementById('pair-x3')
  const disable = document.getElementById('disable-x3')
  const deviceLabel = document.getElementById('x3-device')
  const key = 'insta360-device'
  let device
  let writer
  let sending
  let retry
  let generation = 0
  let sequence = 1
  let queue = Promise.resolve()

  function report(text) {
    message.textContent = text
    message.hidden = !text || !sending
  }

  function state(label) {
    badge.textContent = 'X3 ' + label
    badge.dataset.state = label
    disable.hidden = !localStorage.getItem(key)
    pair.disabled = label === 'connecting'
    pair.textContent = device ? 'Change X3' : 'Pair X3'
    deviceLabel.textContent = device?.name || ''
  }

  function disconnected() {
    const wasConnected = Boolean(writer)
    writer = null
    clearTimeout(retry)
    if (!sending || !device) return
    state('disconnected')
    if (wasConnected) report('X3 link lost. Check recording on the camera.')
    retry = setTimeout(connectDevice, 4000)
  }

  async function connectDevice() {
    const camera = device
    const token = generation
    if (!sending || !camera) return
    clearTimeout(retry)
    state('connecting')
    try {
      const server = await camera.gatt.connect()
      const service = await server.getPrimaryService(0xbe80)
      const control = await service.getCharacteristic(0xbe81)
      const events = await service.getCharacteristic(0xbe82)
      await events.startNotifications()
      if (token !== generation) {
        if (camera !== device) camera.gatt.disconnect()
        return
      }
      if (!server.connected || !(control.properties.write || control.properties.writeWithoutResponse)) {
        throw Error('X3 control unavailable')
      }
      writer = control
      state('connected')
    } catch {
      if (token === generation) disconnected()
    }
  }

  function release() {
    generation++
    clearTimeout(retry)
    writer = null
    device?.removeEventListener('gattserverdisconnected', disconnected)
    device?.gatt.disconnect()
    device = null
    state('off')
  }

  function attach(camera) {
    release()
    device = camera
    localStorage.setItem(key, camera.id)
    camera.addEventListener('gattserverdisconnected', disconnected)
    connectDevice()
  }

  pair.onclick = async () => {
    if (!navigator.bluetooth?.requestDevice) {
      report('Bluetooth unavailable. Open the local recorder in Windows Edge or Chrome.')
      return
    }
    const token = generation
    try {
      const camera = await navigator.bluetooth.requestDevice({
        filters: [{ namePrefix: 'Insta360 X3' }, { namePrefix: 'X3' }, { services: [0xbe80] }],
        optionalServices: [0xbe80]
      })
      if (sending && token === generation) {
        report('')
        attach(camera)
      }
    } catch (error) {
      if (error.name !== 'NotFoundError') report('X3 pairing failed. Check Bluetooth permissions and retry.')
    }
  }
  disable.onclick = () => {
    localStorage.removeItem(key)
    release()
    report('')
  }

  async function setSending(enabled) {
    if (sending === enabled) return
    sending = enabled
    badge.hidden = document.getElementById('x3-settings').hidden = !enabled
    release()
    report('')
    const id = localStorage.getItem(key)
    if (!enabled || !id) return
    state('disconnected')
    const token = generation
    const devices = await navigator.bluetooth?.getDevices?.().catch(() => [])
    if (token !== generation) return
    const camera = devices?.find(item => item.id === id)
    if (camera) attach(camera)
    else report('Select Pair X3 in Settings to reconnect the camera.')
  }

  function send(command, camera) {
    const action = command === 4 ? 'Start' : 'Stop'
    queue = queue.then(async () => {
      if (device !== camera || !writer || !camera.gatt.connected) throw Error('Disconnected')
      const packet = new Uint8Array([16, 0, 0, 0, 4, 0, 0, command, 0, 2, 0, 0, 0, 128, 0, 0])
      const id = sequence++
      packet.set([id & 255, (id >> 8) & 255, (id >> 16) & 255], 10)
      const control = writer
      if (control.properties.write) await control.writeValueWithResponse(packet)
      else await control.writeValueWithoutResponse(packet)
      if (control === writer) report('X3 ' + action + ' sent. Recording status unconfirmed.')
    }).catch(() => report('X3 ' + action + ' failed. Check the camera.'))
  }

  function start(session) {
    if (!localStorage.getItem(key)) return
    if (!writer || !device?.gatt.connected) {
      report('X3 disconnected at start. Recording on the tablet only.')
      return
    }
    session.x3 = device
    send(4, device)
  }

  function stop(session) {
    if (!session.x3) return
    send(5, session.x3)
    session.x3 = null
  }
  return { start, stop, setSending }
})()
