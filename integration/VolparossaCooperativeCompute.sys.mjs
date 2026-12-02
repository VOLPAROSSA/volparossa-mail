// SPDX-License-Identifier: GPL-3.0-only
// Cooperative public-task protocol shared by the Gecko source overlay and MailExtension.

import { GeckoComputeChannel } from "./GeckoComputeChannel.sys.mjs";

export const VOLPAROSSA_PUBLIC_PROVIDER = "volparossa:public";
export const PUBLIC_SOCKET_PREF = "mail.volparossa.compute.public_socket";
const VERSION = 1;
const MAX_REQUEST = 32768;
const MAX_RESPONSE = 65536;
const MAX_IDS = 256;
const encoder = new TextEncoder();
const errors = new Set([
  "busy", "invalid_request", "handshake_required", "no_such_task", "cancelled",
  "execution_failed", "cleanup_unconfirmed", "deadline_exceeded", "storage_bound",
]);

export class VolparossaCooperativeComputeError extends Error {
  constructor(code) {
    super(code);
    this.code = code;
  }
}

function fail(code) {
  throw new VolparossaCooperativeComputeError(code);
}

function text(value, maximum, code) {
  if (typeof value !== "string" || !value.trim() || value.includes("\0") || encoder.encode(value).length > maximum) {
    fail(code);
  }
  return value;
}

/** One connection owns its pending work. Closing it never migrates work to another broker. */
export class VolparossaCooperativeCompute {
  static async connect({ socketPath = Services.prefs.getStringPref(PUBLIC_SOCKET_PREF, "") } = {}) {
    if (Services.appinfo.processType !== Ci.nsIXULRuntime.PROCESS_TYPE_DEFAULT) {
      fail("unavailable");
    }
    // Only explicit local-owner configuration, never a page URL or page-supplied endpoint.
    if (typeof socketPath !== "string" || !socketPath.startsWith("/") ||
        socketPath.includes("\0") || encoder.encode(socketPath).length > 107) {
      fail("not_configured");
    }
    const file = Cc["@mozilla.org/file/local;1"].createInstance(Ci.nsIFile);
    file.initWithPath(socketPath);
    const socketService = Cc["@mozilla.org/network/socket-transport-service;1"]
      .getService(Ci.nsISocketTransportService);
    const clock = ChromeUtils.importESModule("resource://gre/modules/Timer.sys.mjs");
    const id = () => Cc["@mozilla.org/uuid-generator;1"].getService(Ci.nsIUUIDGenerator)
      .generateUUID().toString().replace(/[{}-]/g, "");
    return VolparossaCooperativeCompute.connectChannel(
      new GeckoComputeChannel(socketService.createUnixDomainTransport(file), MAX_RESPONSE), { clock, id });
  }

  static async connectChannel(channel, {
    clock = globalThis, id = () => globalThis.crypto.randomUUID().replaceAll("-", ""),
  } = {}) {
    const client = new VolparossaCooperativeCompute(channel, clock, id);
    try {
      channel.start(response => {
        try {
          if (encoder.encode(JSON.stringify(response)).length > MAX_RESPONSE) fail("invalid_response");
          client._response(response);
        } catch {
          client.close("invalid_response");
        }
      }, code => client.close(code));
      client.capabilities = await client._request({ type: "capabilities" }, 5000).finished;
      return client;
    } catch (error) {
      client.close();
      throw error instanceof VolparossaCooperativeComputeError ? error : new VolparossaCooperativeComputeError("unavailable");
    }
  }

  constructor(channel, clock, id) {
    this.channel = channel;
    this.clock = clock;
    this.id = id;
    this.pending = new Map();
    this.issued = new Set();
    this.closed = false;
    this.capabilities = null;
    this.active = null;
  }

  submit({ question, context, license, public_content, rights_confirmed, onAdmitted = () => {} }) {
    if (!this.capabilities || this.closed) {
      fail("unavailable");
    }
    if (this.active) {
      fail("busy");
    }
    text(question, 512, "invalid_question");
    text(context, 4096, "invalid_context");
    if (public_content !== true || rights_confirmed !== true) {
      fail("public_consent_required");
    }
    if (!["GPL-3.0-only", "CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0"].includes(license)) {
      fail("invalid_license");
    }
    const request = this._request(
      { type: "submit", question, context, license, public_content, rights_confirmed },
      (this.capabilities.max_task_seconds + 15) * 1000,
      onAdmitted
    );
    return { ...request, cancel: () => this.cancel(request.id) };
  }

  cancel(taskId) {
    if (taskId !== this.active || !this.pending.has(taskId)) {
      return Promise.reject(new VolparossaCooperativeComputeError("no_such_task"));
    }
    if (this.pending.get(taskId).cancellation) {
      return this.pending.get(taskId).cancellation;
    }
    const request = this._request({ type: "cancel", task_id: taskId }, 5000);
    this.pending.get(taskId).cancellation = request.finished;
    return request.finished;
  }

  close(code = this.active ? "cleanup_unconfirmed" : "unavailable") {
    if (this.closed) {
      return;
    }
    this.closed = true;
    for (const pending of this.pending.values()) {
      this.clock.clearTimeout(pending.timer);
      pending.reject(new VolparossaCooperativeComputeError(code));
    }
    this.pending.clear();
    this.active = null;
    this.channel.close();
  }

  _request(operation, timeout, onAdmitted = () => {}) {
    if (this.closed || this.issued.size >= MAX_IDS) {
      fail("unavailable");
    }
    const id = this.id();
    if (!/^[0-9a-f]{32}$/.test(id) || this.issued.has(id)) {
      fail("invalid_response");
    }
    const envelope = { version: VERSION, id, operation };
    if (encoder.encode(JSON.stringify(envelope)).length > MAX_REQUEST) {
      fail("invalid_request");
    }
    const finished = new Promise((resolve, reject) => {
      this.pending.set(id, {
        type: operation.type, taskId: operation.task_id, resolve, reject, onAdmitted,
        admitted: false,
        timer: this.clock.setTimeout(() => this.close(operation.type === "submit" ? "cleanup_unconfirmed" : "unavailable"), timeout),
      });
    });
    this.issued.add(id);
    if (operation.type === "submit") this.active = id;
    try { this.channel.send(envelope); } catch { this.close(); }
    return { id, finished };
  }

  _response(response) {
    if (!response || response.version !== VERSION || typeof response.id !== "string" ||
        !/^[0-9a-f]{32}$/.test(response.id)) {
      fail("invalid_response");
    }
    const pending = this.pending.get(response.id);
    if (!pending) {
      fail("invalid_response");
    }
    if (response.event === "admitted" && pending.type === "submit" && !pending.admitted) {
      pending.admitted = true;
      pending.onAdmitted();
      return;
    }
    let result;
    if (response.event === "capabilities" && pending.type === "capabilities") {
      const caps = response.capabilities;
      if (!caps || caps.visibility !== "public_cooperative" || caps.network_access !== true ||
          caps.private_data_supported !== false || caps.public_cache !== true || caps.training !== false ||
          caps.cloud_fallback !== false || caps.max_question_bytes !== 512 || caps.max_context_bytes !== 4096 ||
          caps.max_request_bytes !== MAX_REQUEST || caps.max_response_bytes !== MAX_RESPONSE ||
          caps.execution_slots !== 1 || caps.max_connections !== 8 ||
          caps.retained_public_receipts !== true || caps.remote_erasure_guaranteed !== false ||
          caps.model_execution_proven !== false || typeof caps.quarantined !== "boolean" ||
          !Number.isInteger(caps.max_seconds) || caps.max_seconds < 1 || caps.max_seconds > 600 ||
          !Number.isInteger(caps.max_task_seconds) || caps.max_task_seconds < 1 ||
          caps.max_task_seconds > 7200 || typeof caps.model_profile !== "string" ||
          !caps.model_profile || caps.model_profile.length > 128) {
        fail("invalid_response");
      }
      result = Object.freeze({ ...caps });
    } else if (response.event === "result" && pending.type === "submit" && pending.admitted) {
      result = response.result;
      const keys = value => Array.isArray(value) && value.length <= 4 &&
        value.every(key => typeof key === "string" && /^[0-9a-f]{64}$/.test(key) && !/^0+$/.test(key)) &&
        new Set(value).size === value.length;
      if (!result || result.cleanup?.complete !== true || result.remote_cleanup_confirmed !== true ||
          result.retained_public_receipts !== true || result.model_answer_correctness_proven !== false ||
          result.semantic_completeness_proven !== false ||
          typeof result.output?.text !== "string" || result.output.text.includes("\0") ||
          typeof result.answer_complete !== "boolean" || typeof result.execution_complete !== "boolean" ||
          !["complete", "incomplete"].includes(result.answer_status) ||
          result.answer_complete !== (result.answer_status === "complete") ||
          !keys(result.provider_keys) || !keys(result.selected_provider_keys) ||
          result.selected_provider_keys.length < 2 ||
          !result.provider_keys.every(key => result.selected_provider_keys.includes(key)) ||
          !["single_source_answer", "hierarchical_peer_synthesis", "hierarchical_peer_synthesis_incomplete",
            "awaiting_fragments_before_peer_synthesis", "incomplete_fragment_answers",
            "ordered_source_ranges_not_neural_synthesis"].includes(result.joining) ||
          !Number.isInteger(result.package_count) || result.package_count < 1 ||
          !Number.isInteger(result.total_parts) || result.total_parts < 1 ||
          !Number.isInteger(result.synthesis_levels) || result.synthesis_levels < 0 ||
          result.synthesis_levels > 16 || !/^[0-9a-f]{64}$/.test(result.source_manifest_id || "") ||
          (result.answer_complete && (!result.execution_complete || !result.output.text.trim() ||
            !result.provider_keys.length ||
            !["single_source_answer", "hierarchical_peer_synthesis"].includes(result.joining)))) {
        fail("invalid_response");
      }
    } else if (response.event === "cancel_requested" && pending.type === "cancel" && response.task_id === pending.taskId) {
      result = { task_id: response.task_id };
    } else if (response.event !== "error" || !errors.has(response.code)) {
      fail("invalid_response");
    }
    this.pending.delete(response.id);
    this.clock.clearTimeout(pending.timer);
    if (response.id === this.active) {
      this.active = null;
    }
    if (response.event === "error") {
      pending.reject(new VolparossaCooperativeComputeError(response.code));
    } else {
      pending.resolve(result);
    }
  }
}
