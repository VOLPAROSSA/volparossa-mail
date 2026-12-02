// SPDX-License-Identifier: GPL-3.0-only

const decoder = new TextDecoder("utf-8", { fatal: true });

export class GeckoComputeChannel {
  constructor(transport, maxResponse) {
    this.transport = transport;
    this.maxResponse = maxResponse;
    this.header = new Uint8Array(4);
    this.headerUsed = 0;
    this.body = null;
    this.bodyUsed = 0;
    this.outgoing = [];
    this.closed = false;
  }

  start(receive, disconnect) {
    this.receive = receive;
    this.disconnect = disconnect;
    this.transport.setTimeout(Ci.nsISocketTransport.TIMEOUT_CONNECT, 5);
    this.input = this.transport.openInputStream(0, 0, 0);
    this.output = this.transport.openOutputStream(0, 0, 0).QueryInterface(Ci.nsIAsyncOutputStream);
    this.pump = Cc["@mozilla.org/network/input-stream-pump;1"].createInstance(Ci.nsIInputStreamPump);
    this.pump.init(this.input, 0, 0, true);
    this.pump.asyncRead(this);
  }

  QueryInterface = ChromeUtils.generateQI(["nsIStreamListener", "nsIRequestObserver", "nsIOutputStreamCallback"]);

  send(envelope) {
    if (this.closed || this.outgoing.length >= 3) {
      throw new Error("unavailable");
    }
    const payload = new TextEncoder().encode(JSON.stringify(envelope));
    const frame = new Uint8Array(4 + payload.length);
    new DataView(frame.buffer).setUint32(0, payload.length);
    frame.set(payload, 4);
    this.outgoing.push({ frame, offset: 0 });
    this._flush();
  }

  close() {
    this.closed = true;
    this.outgoing.length = 0;
    this.body = null;
    try { this.pump.cancel(Cr.NS_BINDING_ABORTED); } catch {}
    try { this.input.close(); } catch {}
    try { this.output.close(); } catch {}
    try { this.transport.close(Cr.NS_BINDING_ABORTED); } catch {}
  }

  _flush() {
    while (this.outgoing.length && !this.closed) {
      const next = this.outgoing[0];
      const bytes = next.frame.subarray(next.offset, next.offset + 8192);
      let written;
      try {
        written = this.output.write(String.fromCharCode(...bytes), bytes.length);
      } catch (error) {
        if (error.result !== Cr.NS_BASE_STREAM_WOULD_BLOCK) {
          throw error;
        }
        written = 0;
      }
      next.offset += written;
      if (next.offset === next.frame.length) {
        this.outgoing.shift();
      } else {
        this.output.asyncWait(this, 0, 0, Services.tm.currentThread);
        return;
      }
    }
  }

  onOutputStreamReady() {
    try { this._flush(); } catch { this.disconnect(); }
  }

  onStartRequest() {}

  onStopRequest() {
    this.disconnect();
  }

  onDataAvailable(_request, input, _offset, count) {
    if (this.closed) {
      return;
    }
    const binary = Cc["@mozilla.org/binaryinputstream;1"].createInstance(Ci.nsIBinaryInputStream);
    binary.setInputStream(input);
    try {
      while (count) {
        const length = Math.min(count, 8192);
        this._consume(new Uint8Array(binary.readByteArray(length)));
        count -= length;
      }
    } catch {
      this.disconnect("invalid_response");
    }
  }

  _consume(bytes) {
    let offset = 0;
    while (offset < bytes.length && !this.closed) {
      if (!this.body) {
        const length = Math.min(4 - this.headerUsed, bytes.length - offset);
        this.header.set(bytes.subarray(offset, offset + length), this.headerUsed);
        this.headerUsed += length;
        offset += length;
        if (this.headerUsed !== 4) {
          continue;
        }
        const size = new DataView(this.header.buffer).getUint32(0);
        if (!size || size > this.maxResponse) {
          throw new Error("invalid_response");
        }
        this.body = new Uint8Array(size);
        this.bodyUsed = 0;
      }
      const length = Math.min(this.body.length - this.bodyUsed, bytes.length - offset);
      this.body.set(bytes.subarray(offset, offset + length), this.bodyUsed);
      this.bodyUsed += length;
      offset += length;
      if (this.bodyUsed === this.body.length) {
        const response = JSON.parse(decoder.decode(this.body));
        this.body = null;
        this.headerUsed = 0;
        this.receive(response);
      }
    }
  }
}
