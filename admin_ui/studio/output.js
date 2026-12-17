// The Python worker only sends another block after Web Audio consumes one.
// A paused or overloaded browser cannot accumulate an unbounded playback delay.
class StudioOutput extends AudioWorkletProcessor {
  constructor({processorOptions: {frames, window}}) {
    super();
    this.buffer = new Float32Array(frames * window * 2);
    this.frames = frames;
    this.start = this.available = this.used = this.underruns = 0;
    this.ready = false;
    this.port.onmessage = ({data}) => {
      const pcm = new Float32Array(data);
      const end = (this.start + this.available) % this.buffer.length;
      this.buffer.set(pcm, end);
      this.available += pcm.length;
      if (this.available >= this.buffer.length * .72) this.ready = true;
    };
  }
  process(inputs, outputs) {
    const [left, right] = outputs[0];
    if (!this.ready) return true;
    for (let i = 0; i < left.length; i++) {
      if (!this.available) {
        this.underruns++;
        this.ready = false;
        break;
      }
      left[i] = this.buffer[this.start++];
      right[i] = this.buffer[this.start++];
      if (this.start === this.buffer.length) this.start = 0;
      this.available -= 2;
      this.used++;
    }
    if (this.used >= Math.max(this.frames, sampleRate * .004) || !this.ready) {
      const blocks = Math.floor(this.used / this.frames);
      if (blocks) this.port.postMessage({blocks, underruns:this.underruns});
      this.used -= blocks * this.frames;
    }
    return true;
  }
}
registerProcessor("studio-output", StudioOutput);
