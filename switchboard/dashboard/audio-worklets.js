/* Audio worklets for browser calls.
   mic-capture: downsamples the microphone to 8 kHz and posts 20 ms frames.
   player:      plays 8 kHz audio at the device rate, with Twilio-style "marks"
                (report when playback reaches a point) and "clear" (barge-in).
                It also reports its play position about every 20 ms, so live captions
                can show each word as the audio carrying it is heard. */

class MicCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.step = sampleRate / 8000;   // input samples per output sample
    this.acc = 0; this.sum = 0; this.cnt = 0;
    this.frame = new Float32Array(160); this.n = 0;
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      this.sum += ch[i]; this.cnt++; this.acc += 1;
      if (this.acc >= this.step) {           // box-filter average = cheap anti-aliasing
        this.acc -= this.step;
        this.frame[this.n++] = this.sum / this.cnt;
        this.sum = 0; this.cnt = 0;
        if (this.n === 160) { this.port.postMessage(this.frame.slice(0)); this.n = 0; }
      }
    }
    return true;
  }
}

class Player extends AudioWorkletProcessor {
  constructor() {
    super();
    this.N = 8000 * 120;                     // two minutes of 8 kHz audio
    this.buf = new Float32Array(this.N);
    this.w = 0;                              // samples written (monotonic)
    this.r = 0;                              // read position, fractional (monotonic)
    this.step = 8000 / sampleRate;
    this.marks = [];
    this.busy = false;
    this.ticks = 0;
    this.port.onmessage = (e) => {
      const m = e.data;
      if (m.type === "audio") {
        if (this.r >= this.w) this.r = this.w;       // resume cleanly after a gap
        for (let i = 0; i < m.samples.length; i++) this.buf[(this.w + i) % this.N] = m.samples[i];
        this.w += m.samples.length;
      } else if (m.type === "mark") {
        this.marks.push({ name: m.name, at: this.w });
      } else if (m.type === "clear") {
        this.port.postMessage({ type: "pos", pos: Math.floor(this.r), w: this.w, cleared: true });
        this.r = this.w;
        for (const k of this.marks) this.port.postMessage({ type: "mark", name: k.name });
        this.marks = [];
      }
    };
  }
  process(_inputs, outputs) {
    const out = outputs[0];
    const L = out[0];
    for (let i = 0; i < L.length; i++) {
      if (this.r + 1 < this.w) {
        const j = Math.floor(this.r), f = this.r - j;
        L[i] = this.buf[j % this.N] * (1 - f) + this.buf[(j + 1) % this.N] * f;
        this.r += this.step;
      } else {
        L[i] = 0;
        if (this.r < this.w) this.r = this.w;        // play out the last sample
      }
    }
    for (let c = 1; c < out.length; c++) out[c].set(L);
    while (this.marks.length && this.r >= this.marks[0].at - 1) {
      this.port.postMessage({ type: "mark", name: this.marks.shift().name });
    }
    if (++this.ticks % 8 === 0) this.port.postMessage({ type: "pos", pos: Math.floor(this.r), w: this.w });
    const busy = this.r + 1 < this.w;
    if (busy !== this.busy) { this.busy = busy; this.port.postMessage({ type: "busy", busy }); }
    return true;
  }
}

registerProcessor("mic-capture", MicCapture);
registerProcessor("player", Player);
