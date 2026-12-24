// The sound of the call in the browser: listening, and speaking when the person takes the call over.

import { t } from "./texts.js"

const decoders = {
  PCMU: Float32Array.from({ length: 256 }, (_, byte) => {
    const value = ~byte & 0xff
    const magnitude = (((value & 15) << 3) + 132) << ((value >> 4) & 7)
    return ((value & 128 ? 132 - magnitude : magnitude - 132) / 32768)
  }),
  PCMA: Float32Array.from({ length: 256 }, (_, byte) => {
    const value = byte ^ 0x55
    const exponent = (value >> 4) & 7
    const magnitude = exponent ? (((value & 15) << 4) + 264) << (exponent - 1) : ((value & 15) << 4) + 8
    return (value & 128 ? magnitude : -magnitude) / 32768
  }),
}

// The nearest code for every 13-bit value, found once from the decoder itself.
const encoders = Object.fromEntries(
  Object.entries(decoders).map(([name, decoder]) => {
    const codes = [...decoder.keys()].sort((a, b) => decoder[a] - decoder[b])
    const table = new Uint8Array(8193)
    let nearest = 0
    for (let i = 0; i <= 8192; i++) {
      const value = i / 4096 - 1
      while (nearest < 255 && Math.abs(decoder[codes[nearest + 1]] - value) <= Math.abs(decoder[codes[nearest]] - value)) nearest++
      table[i] = codes[nearest]
    }
    return [name, table]
  }),
)

export const encode = (codec, sound) =>
  Uint8Array.from(sound, (value) => encoders[codec][Math.round((Math.max(-1, Math.min(1, value)) + 1) * 4096)])
export const decode = (codec, frame) => Float32Array.from(frame, (byte) => decoders[codec][byte])

// Plays what comes from a socket as it comes. `onend(problem)` is called once, `stop()` ends it early.
export function playStream(path, onstart, onend) {
  const context = new AudioContext({ sampleRate: 8000 }) // the sound of the phone line, G.711
  const socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}${path}`)
  socket.binaryType = "arraybuffer"
  let until = 0 // when all the sound received so far has been heard
  let ending
  const stop = (problem = "") => {
    if (context.state === "closed") return
    clearTimeout(ending)
    socket.close()
    context.close()
    onend(problem)
  }
  socket.onmessage = ({ data }) => {
    if (typeof data === "string") return stop(JSON.parse(data).error)
    const sound = decode("PCMU", new Uint8Array(data))
    if (!sound.length || context.state === "closed") return
    if (!until) onstart()
    const piece = context.createBuffer(1, sound.length, 8000)
    piece.copyToChannel(sound, 0)
    const player = new AudioBufferSourceNode(context, { buffer: piece })
    player.connect(context.destination)
    const at = Math.max(until, context.currentTime + (until ? 0.02 : 0.15)) // a little in hand, so that it does not stutter
    player.start(at)
    until = at + piece.duration
  }
  socket.onclose = () => {
    if (until) ending = setTimeout(stop, Math.max(0, until - context.currentTime) * 1000 + 100)
    else stop(t("There is no sound to listen to."))
  }
  return () => stop()
}

export class CallSound {
  // `onlevel([theirs, ours])` says how loud each side is, `onend` that the sound is over.
  constructor(onlevel, onend) {
    this.onlevel = onlevel
    this.onend = onend
    this.holding = false
  }

  async start() {
    this.context = new AudioContext({ latencyHint: "interactive" })
    await this.context.audioWorklet.addModule("/static/js/worklets.js")
    this.speaker = new AudioWorkletNode(this.context, "phone-out", { numberOfInputs: 0, outputChannelCount: [2] })
    this.speaker.port.onmessage = ({ data }) => this.onlevel(data)
    this.speaker.connect(this.context.destination)
    await this.context.resume()
    this.socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/audio`)
    this.socket.binaryType = "arraybuffer"
    await new Promise((ready, fail) => {
      this.socket.onmessage = ({ data }) => {
        if (typeof data === "string") {
          const message = JSON.parse(data)
          if (message.type === "codec") {
            this.codec = message.codec
            ready()
          } else this.answered?.(message.done)
          return
        }
        const frame = new Uint8Array(data)
        this.speaker.port.postMessage({ side: frame[0], sound: decode(this.codec, frame.subarray(1)) })
      }
      this.socket.onclose = () => {
        fail(new Error(t("There is no sound to listen to.")))
        this.stop()
      }
    })
  }

  async take() {
    try {
      this.microphone = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      })
    } catch {
      throw new Error(t("The browser has no access to the microphone. Allow it and try again."))
    }
    const answer = new Promise((answered) => (this.answered = answered))
    this.socket.send(JSON.stringify({ action: "take" }))
    if (!(await answer)) {
      this.closeMicrophone()
      throw new Error(t("The call cannot be taken over now."))
    }
    this.holding = true
    this.speaker.port.postMessage({ muted: [false, true] }) // nobody wants to hear themselves
    this.source = this.context.createMediaStreamSource(this.microphone)
    this.input = new AudioWorkletNode(this.context, "phone-in", { numberOfOutputs: 0, channelCount: 1, channelCountMode: "explicit" })
    this.input.port.onmessage = ({ data }) => {
      if (this.holding && this.socket.readyState === WebSocket.OPEN) this.socket.send(encode(this.codec, data))
    }
    this.source.connect(this.input)
  }

  giveBack() {
    this.holding = false
    this.closeMicrophone()
    this.speaker.port.postMessage({ muted: [false, false] })
    this.socket.send(JSON.stringify({ action: "give_back" }))
  }

  closeMicrophone() {
    this.source?.disconnect()
    this.microphone?.getTracks().forEach((track) => track.stop())
    this.source = this.microphone = null
  }

  stop() {
    if (this.stopped) return
    this.stopped = true
    this.holding = false
    this.closeMicrophone()
    this.socket?.close()
    this.context?.close()
    this.onend()
  }
}
