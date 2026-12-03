// SPDX-License-Identifier: GPL-3.0-only
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import {runInNewContext} from "node:vm";

const source = name => readFileSync(new URL("../" + name, import.meta.url), "utf8");
const manifest = JSON.parse(source("manifest.json"));
const page = "moz-extension://volparossa-test/draft.html";
const folder = {id: "local-drafts", accountId: "local", specialUse: ["drafts"]};
const draft = {id: 41, folder, headerMessageId: "selected@example.test", author: "owner@example.test",
  recipients: ["peer@example.test"], ccList: [], bccList: [], subject: "Selected draft"};

const envelope = {from: "owner@example.test", to: ["peer@example.test"], cc: [], bcc: [], isModified: false};

function background(initial, {allowCompose = true, preferred = false, route = "prefer_paired",
  retained = "ordinary_mail_required"} = {}) {
  let click, clickCompose, receive, save, beforeSend, close, grant, revoke, tick = 0, selection = initial, serial = 0;
  let activeWindow = 4;
  const calls = [];
  const native = [];
  const openedWindows = [];
  const compose = {
    onAfterSave: {
      addListener: listener => { save = listener; },
      removeListener: listener => { if (save === listener) save = undefined; },
    },
    onBeforeSend: {
      addListener: listener => { beforeSend = listener; },
      removeListener: listener => { if (beforeSend === listener) beforeSend = undefined; },
    },
  };
  const api = {
    browserAction: {onClicked: {addListener: listener => { click = listener; }}},
    composeAction: {onClicked: {addListener: listener => { clickCompose = listener; }}},
    storage: {local: {get: async () => ({preferPairedMail: preferred})}},
    accounts: {get: async () => ({type: "none"})},
    messages: {get: async () => draft, getRaw: async () => new Blob(["Saved correspondence"])},
    permissions: {
      request: async ({permissions}) => {
        assert.equal(permissions.join(","), "compose");
        if (allowCompose) {
          api.compose = compose;
          grant({permissions});
        }
        return allowCompose;
      },
      onAdded: {addListener: listener => { grant = listener; }},
      onRemoved: {addListener: listener => { revoke = listener; }},
    },
    mailTabs: {getSelectedMessages: async () => {
      calls.push("selection");
      activeWindow = 12;
      return selection;
    }},
    tabs: {
      create: async ({url, windowId}) => {
        if (new URL(url).searchParams.has("compose")) assert.equal(windowId, 15);
        openedWindows.push(windowId ?? activeWindow);
        calls.push("open");
        selection = {messages: [{...draft, id: 99}]};
        return url;
      },
      onRemoved: {addListener: listener => { close = listener; }},
    },
    windows: {create: async ({type}) => {
      assert.equal(type, "normal");
      return {id: 15};
    }},
    runtime: {
      getURL: () => page,
      getManifest: () => manifest,
      sendNativeMessage: async (host, request) => {
        native.push({host, ...request});
        if (request.operation === "classify_compose_route" && route) return {status: route};
        if (request.operation === "review_selected_draft") return {status: retained};
        throw new Error("native health check unavailable");
      },
      onMessage: {addListener: listener => { receive = listener; }},
    },
  };
  let lastUrl;
  const openTab = api.tabs.create;
  api.tabs.create = async details => {
    lastUrl = await openTab(details);
    return lastUrl;
  };
  runInNewContext(source("local-draft.js") + "\n" + source("background.js"), {
    browser: api, URL, btoa, crypto: {randomUUID: () => String(++serial)}, Date: {now: () => tick},
  });
  return {
    calls,
    native,
    openedWindows,
    open: () => click({id: 7, windowId: 4}),
    compose: (id = 8) => clickCompose({id}),
    send: (details = envelope, id = 8) => beforeSend?.({id}, details),
    lastReview: () => lastUrl,
    grant: () => api.permissions.request({permissions: ["compose"]}),
    save: (messages, options = {}, id = 8) => save?.({id}, {mode: "draft", messages, ...options}),
    close,
    revoke: () => {
      delete api.compose;
      revoke({permissions: ["compose"]});
    },
    advance: milliseconds => { tick += milliseconds; },
    read: (url, sender = url) => receive({review: new URL(url).searchParams.get("review")}, {url: sender}),
    allowOrdinary: url => receive({review: new URL(url).searchParams.get("review"), allowOrdinary: true}, {url}),
  };
}

async function preview(background, url, current, accountType = "none") {
  const elements = new Map();
  for (const id of ["status", "send", "from", "to", "subject", "details", "saved-version", "ordinary", "prefer-paired"]) {
    elements.set(id, {disabled: true, hidden: true, textContent: "",
      addEventListener(_, listener) { this.click = listener; }});
  }
  const lookedUp = [];
  const reviewed = [];
  await runInNewContext(source("local-draft.js") + "\n" + source("draft.mjs"), {
    browser: {
      runtime: {
        getManifest: () => manifest,
        sendMessage: async () => background.read(url),
        sendNativeMessage: async (host, request) => {
          reviewed.push({host, ...request});
          return {status: "ready_for_private_delivery"};
        },
      },
      permissions: {request: background.grant},
      storage: {local: {get: async () => ({preferPairedMail: false})}},
      accounts: {get: async () => ({type: accountType})},
      messages: {
        get: async id => { lookedUp.push(id); return current; },
        getRaw: async id => {
          assert.equal(id, draft.id);
          return new Blob(["MIME of the selected draft"]);
        },
      },
    },
    document: {getElementById: id => elements.get(id)}, location: {href: url}, URL, btoa,
  });
  return {elements, lookedUp, reviewed};
}

test("the review keeps the selected draft and its source window when focus changes", async () => {
  const state = background({messages: [draft]});
  const url = await state.open();
  assert.deepEqual(state.calls, ["selection", "open"]);
  assert.deepEqual(state.openedWindows, [4]);
  const opened = await preview(state, url, draft);
  assert.deepEqual(opened.lookedUp, [draft.id]);
  assert.equal(opened.elements.get("subject").textContent, draft.subject);
  assert.equal(opened.elements.get("send").disabled, false);
  assert.deepEqual(opened.reviewed, [{host: "org.volparossa.peer_mail", version: 1,
    operation: "review_selected_draft", message: btoa("MIME of the selected draft"), addon_version: manifest.version}]);
});

test("startup probes only the registered native host without reading drafts", () => {
  const state = background({messages: [draft]});
  assert.deepEqual(state.native, [{host: "org.volparossa.peer_mail", version: 1,
    operation: "check_managed_health", addon_version: manifest.version}]);
  assert.deepEqual(state.calls, []);
});

test("Send with paired preference opens review for the saved draft and stops SMTP", async () => {
  const state = background(null, {preferred: true});
  await state.grant();
  state.save([draft]);
  assert.equal((await state.send()).cancel, true);
  assert.equal(new URL(state.lastReview()).searchParams.get("compose"), "preferred");
  assert.equal((await state.read(state.lastReview())).id, draft.id);
  assert.equal((await state.send({...envelope, isModified: true})).cancel, true);
  assert.equal(await state.read(state.lastReview()), undefined);
  assert.equal(state.native.filter(call => call.operation === "send_selected_draft").length, 0);
});

test("ordinary permission expires and applies to one send from the same composer", async () => {
  const state = background(null, {preferred: true});
  await state.grant();
  assert.equal((await state.send()).cancel, true);
  state.advance(40_000);
  assert.equal(await state.allowOrdinary(state.lastReview()), true);
  state.advance(25_000);
  assert.equal((await state.send(envelope, 9)).cancel, true);
  assert.equal(await state.send(), undefined);
  assert.equal((await state.send()).cancel, true);
  assert.equal(await state.allowOrdinary(state.lastReview()), true);
  state.advance(60_000);
  assert.equal((await state.send()).cancel, true);
});

test("known ordinary or explicitly encrypted mail proceeds and unknown or retained routes stop", async () => {
  for (const [options, expected] of [
    [{preferred: true, route: "ordinary_mail_required"}, false],
    [{preferred: true, route: "ordinary_mail_required", retained: "existing_selection"}, true],
    [{preferred: true, route: null}, true],
    [{preferred: false}, false],
  ]) {
    const state = background(null, options);
    await state.grant();
    state.save([draft]);
    assert.equal((await state.send())?.cancel === true, expected);
    assert.equal(await state.send({...envelope, selectedEncryptionTechnology: {encryptBody: true}}), undefined);
  }
});

test("wrong pages cannot claim a review; its own page can only claim it once", async () => {
  const state = background({messages: [draft]});
  const url = await state.open();
  assert.equal(await state.read(url, page), undefined);
  assert.equal((await state.read(url)).id, draft.id);
  assert.equal(await state.read(url), undefined);
});

test("ambiguous, expired and changed selections cannot reach the native host", async () => {
  for (const selection of [{messages: []}, {messages: [draft, draft]}, {id: "more", messages: [draft]}]) {
    const state = background(selection);
    assert.equal(await state.open(), page);
  }
  const expired = background({messages: [draft]});
  const expiredUrl = await expired.open();
  expired.advance(60_000);
  assert.equal(await expired.read(expiredUrl), null);
  for (const current of [null, {...draft, id: 99}, {...draft, headerMessageId: "different"},
    {...draft, folder: {...folder, id: "moved"}}]) {
    const state = background({messages: [draft]});
    const refused = await preview(state, await state.open(), current);
    assert.equal(refused.elements.get("send").disabled, true);
    assert.deepEqual(refused.reviewed, []);
  }
});

test("the compose action reviews the latest saved version from its own window", async () => {
  const state = background(null);
  const permission = await preview(state, await state.compose(), draft);
  assert.equal(permission.elements.get("send").textContent, "Allow compose access");
  await permission.elements.get("send").click();
  assert.match(permission.elements.get("status").textContent, /Save this message/);
  state.save([{...draft, id: 99}], {}, 9);
  assert.equal(new URL(await state.compose()).search, "?compose=saved");
  state.save([{...draft, id: 99}]);
  state.save([draft], {mode: "autoSave"});
  const opened = await preview(state, await state.compose(), draft);
  assert.deepEqual(opened.lookedUp, [draft.id]);
  assert.equal(opened.elements.get("saved-version").hidden, false);
  assert.equal(opened.elements.get("send").disabled, false);
  assert.equal(opened.reviewed[0].operation, "review_selected_draft");
});

test("declined or revoked compose access cannot claim a draft", async () => {
  const declined = background(null, {allowCompose: false});
  declined.save([draft]);
  const blocked = await preview(declined, await declined.compose(), draft);
  assert.equal(blocked.elements.get("send").textContent, "Allow compose access");
  await blocked.elements.get("send").click();
  assert.match(blocked.elements.get("status").textContent, /Compose access was declined/);
  assert.deepEqual(blocked.lookedUp, []);

  const state = background({messages: [draft]});
  const mailReview = await state.open();
  await state.grant();
  state.save([draft]);
  const pending = await state.compose();
  state.revoke();
  assert.equal(await state.read(pending), undefined);
  assert.equal((await state.read(mailReview)).id, draft.id);
  assert.equal(new URL(await state.compose()).search, "?compose=permission");
});

test("remote, failed and closed compose drafts cannot reach native review", async () => {
  const state = background(null);
  await state.grant();
  state.save([draft]);
  const remote = await preview(state, await state.compose(), draft, "imap");
  assert.equal(remote.elements.get("send").disabled, true);
  assert.deepEqual(remote.reviewed, []);

  state.save([], {error: "save failed"});
  assert.equal(new URL(await state.compose()).search, "?compose=saved");
  state.save([draft]);
  state.close(8);
  assert.equal(new URL(await state.compose()).search, "?compose=saved");
});
