// The phone line carries 8,000 samples a second, the browser usually 48,000. These two processors convert between them
// with a windowed sinc filter, so that nothing above the voice band folds back into it.

const LINE = 8000
const STEPS = 64 // table entries between two samples

const sinc = (x) => (x === 0 ? 1 : Math.sin(Math.PI * x) / (Math.PI * x))
const hann = (x) => (Math.abs(x) >= 1 ? 0 : 0.5 + 0.5 * Math.cos(Math.PI * x))

// One half of a symmetrical filter: `half` samples long, passing frequencies below `cutoff` (1 is half the sample rate).
function halfFilter(half, cutoff) {
  const table = new Float32Array(half * STEPS + 2)
  for (let i = 0; i < table.length; i++) table[i] = cutoff * sinc((i / STEPS) * cutoff) * hann(i / STEPS / half)
  return table
}

class Track {
  // The sound of one side, waiting to be played.
  constructor() {
    this.samples = new Float32Array(LINE * 2)
    this.start = 0
    this.length = 0
    this.at = 0 // position inside the first sample
    this.playing = false
    this.level = 0
  }

  add(sound) {
    if (this.length + sound.length > LINE / 2) this.drop(this.length - LINE / 10) // too far behind: catch up
    for (let i = 0; i < sound.length; i++) this.samples[(this.start + this.length + i) % this.samples.length] = sound[i]
    this.length += sound.length
  }

  drop(count) {
    if (count <= 0) return
    this.start = (this.start + count) % this.samples.length
    this.length -= count
  }
}

class PhoneOut extends AudioWorkletProcessor {
  constructor() {
    super()
    this.half = 8
    this.filter = halfFilter(this.half, 1)
    this.tracks = [new Track(), new Track()]
    this.muted = [false, false]
    this.count = 0
    this.port.onmessage = ({ data }) => {
      if (data.sound) this.tracks[data.side].add(data.sound)
      else this.muted = data.muted
    }
  }

  process(_, [output]) {
    const out = output[0]
    const step = LINE / sampleRate
    this.tracks.forEach((track, side) => {
      if (!track.playing && track.length > LINE * 0.06) track.playing = true
      if (!track.playing) return
      for (let i = 0; i < out.length; i++) {
        if (track.length < this.half * 2) {
          track.playing = false
          break
        }
        let sum = 0
        for (let k = 0; k < this.half * 2; k++) {
          const distance = Math.abs(k - this.half + 1 - track.at)
          sum += track.samples[(track.start + k) % track.samples.length] * this.filter[Math.round(distance * STEPS)]
        }
        track.level = Math.max(track.level, Math.abs(sum))
        if (!this.muted[side]) out[i] += sum
        track.at += step
        while (track.at >= 1) {
          track.at -= 1
          track.drop(1)
        }
      }
    })
    for (let channel = 1; channel < output.length; channel++) output[channel].set(out)
    if (++this.count % 32 === 0) {
      this.port.postMessage(this.tracks.map((track) => track.level))
      for (const track of this.tracks) track.level = 0
    }
    return true
  }
}

class PhoneIn extends AudioWorkletProcessor {
  constructor() {
    super()
    this.ratio = sampleRate / LINE
    this.half = Math.ceil(8 * this.ratio)
    this.filter = halfFilter(this.half, 0.9 / this.ratio)
    this.samples = new Float32Array(this.half * 2 + 4096)
    this.length = this.half // silence before the first sample
    this.at = this.half
    this.frame = new Float32Array(160)
    this.filled = 0
  }

  process([input]) {
    const sound = input[0]
    if (!sound) return true
    this.samples.set(sound, this.length)
    this.length += sound.length
    while (this.at + this.half < this.length) {
      let sum = 0
      for (let i = Math.ceil(this.at - this.half); i < this.at + this.half; i++) {
        sum += this.samples[i] * this.filter[Math.round(Math.abs(i - this.at) * STEPS)]
      }
      this.frame[this.filled++] = sum
      if (this.filled === 160) {
        this.port.postMessage(this.frame.slice())
        this.filled = 0
      }
      this.at += this.ratio
    }
    const spent = Math.floor(this.at) - this.half
    if (spent > 0) {
      this.samples.copyWithin(0, spent, this.length)
      this.length -= spent
      this.at -= spent
    }
    return true
  }
}

registerProcessor("phone-out", PhoneOut)
registerProcessor("phone-in", PhoneIn)
