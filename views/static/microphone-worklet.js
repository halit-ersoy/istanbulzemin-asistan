class MicrophonePCM extends AudioWorkletProcessor {
  constructor() {
    super();
    this.bufferSize = Math.round(sampleRate / 5) * 2; // 200 ms, 16-bit mono PCM
    this.buffer = new ArrayBuffer(this.bufferSize);
    this.samples = new DataView(this.buffer);
    this.offset = 0;
    this.stopped = false;
    this.port.onmessage = () => {
      this.stopped = true;
      this.send();
      this.port.postMessage("flushed");
    };
  }

  send() {
    if (!this.offset) return;
    const bytes =
      this.offset === this.buffer.byteLength
        ? this.buffer
        : this.buffer.slice(0, this.offset);
    this.port.postMessage(bytes, [bytes]);
    this.buffer = new ArrayBuffer(this.bufferSize);
    this.samples = new DataView(this.buffer);
    this.offset = 0;
  }

  process(inputs) {
    if (this.stopped) return false;
    const channel = inputs[0]?.[0];
    if (!channel) return true;
    for (const value of channel) {
      const sample = Math.max(-1, Math.min(1, value));
      this.samples.setInt16(this.offset, sample * 32767, true);
      this.offset += 2;
      if (this.offset === this.buffer.byteLength) this.send();
    }
    return true;
  }
}

registerProcessor("microphone-pcm", MicrophonePCM);
