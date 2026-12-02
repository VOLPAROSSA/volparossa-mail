// SPDX-License-Identifier: GPL-3.0-only

const HOST = "org.volparossa.public_compute";

export class NativeComputeChannel {
  constructor(runtime) {
    this.runtime = runtime;
    this.port = null;
  }

  start(receive, disconnect) {
    const port = this.runtime.connectNative(HOST);
    this.port = port;
    port.onMessage.addListener(receive);
    port.onDisconnect.addListener(() => {
      if (this.port !== port) return;
      this.port = null;
      void this.runtime.lastError;
      disconnect();
    });
  }

  send(envelope) {
    if (!this.port) throw new Error("unavailable");
    this.port.postMessage(envelope);
  }

  close() {
    const port = this.port;
    this.port = null;
    port?.disconnect();
  }
}
