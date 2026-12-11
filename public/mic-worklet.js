// AudioWorklet that collects raw microphone samples into fixed-size blocks and
// hands them to the page, which streams them to the local SonicShare server.
class SonicShareCapture extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.blockSize = (options.processorOptions && options.processorOptions.blockSize) || 4800;
    this.buffer = new Float32Array(this.blockSize);
    this.filled = 0;
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (channel) {
      let offset = 0;
      while (offset < channel.length) {
        const n = Math.min(channel.length - offset, this.blockSize - this.filled);
        this.buffer.set(channel.subarray(offset, offset + n), this.filled);
        this.filled += n;
        offset += n;
        if (this.filled === this.blockSize) {
          // Transfer ownership (no copy), then start a fresh block.
          this.port.postMessage(this.buffer, [this.buffer.buffer]);
          this.buffer = new Float32Array(this.blockSize);
          this.filled = 0;
        }
      }
    }
    return true; // keep running until the page disconnects us
  }
}

registerProcessor("sonicshare-capture", SonicShareCapture);
