// SPDX-License-Identifier: GPL-3.0-only
import assert from "node:assert/strict";
import {setImmediate} from "node:timers/promises";
import {test} from "node:test";
import {CORE, MAIL} from "../jmap.mjs";

const server = "https://mail.example.test:8443";
const accountName = "<img src=private.example.test>";
const mailboxName = "<b>Owner Inbox</b>";
const selected = new Blob(["Subject: synthetic fixture\r\n\r\nBody\r\n"]);
let page = 0;

class Element {
  #listeners = new Map();
  #value = "";
  children = [];
  files = [];
  checked = false;
  textContent = "";

  get value() { return this.#value; }
  set value(value) {
    this.#value = value;
    if (!value) this.files = [];
  }
  addEventListener(type, handler) { this.#listeners.set(type, handler); }
  emit(type) { return this.#listeners.get(type)?.({preventDefault() {}}); }
  append(child) { this.children.push(child); }
  replaceChildren(...children) {
    this.children = children;
    this.value = children[0]?.value ?? "";
  }
  reportValidity() { return true; }
}

async function open(t) {
  const elements = new Map();
  const el = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const window = new Element();
  const permissions = [];
  const requests = [];
  const document = {getElementById: el, createElement: () => new Element()};
  const browser = {permissions: {request: query => new Promise(resolve => permissions.push({query, resolve}))}};
  Object.assign(globalThis, {document, window, browser});
  t.after(() => {
    window.emit("pagehide");
    for (const decision of permissions) decision.resolve(false);
    for (const request of requests) request.resolve(Response.json({}, {status: 503}));
    delete globalThis.document;
    delete globalThis.window;
    delete globalThis.browser;
  });
  t.mock.method(globalThis, "fetch", (url, options) => new Promise(resolve => requests.push({url, options, resolve})));
  await import(new URL(`../ui.mjs?page=${++page}`, import.meta.url));
  el("server").value = server;
  el("username").value = "owner@example.test";
  el("password").value = "synthetic-password";
  return {el, window, permissions, requests};
}

async function reply(ui, step, payload, status = 200) {
  await setImmediate();
  const call = ui.requests.at(-1);
  assert.ok(call);
  assert.equal(new URL(call.url).origin, server);
  if (step.startsWith("/")) assert.equal(new URL(call.url).pathname, step);
  else {
    const [[method, args, id]] = JSON.parse(call.options.body).methodCalls;
    assert.equal(method, step);
    payload = {methodResponses: [[step, {accountId: args.accountId, ...payload}, id]]};
  }
  call.resolve(Response.json(payload, {status}));
}

async function connect(ui) {
  const {el, permissions} = ui;
  el("owner-confirmed").checked = true;
  const connecting = el("connect-form").emit("submit");
  assert.equal(el("password").value, "");
  assert.deepEqual(permissions[0].query, {origins: ["https://mail.example.test/*"]});
  assert.equal(ui.requests.length, 0);
  permissions[0].resolve(true);
  await reply(ui, "/jmap/session", {capabilities: {[CORE]: {maxSizeUpload: 4096}, [MAIL]: {}},
    primaryAccounts: {[MAIL]: "owner"}, accounts: {
      owner: {name: accountName, isReadOnly: false, accountCapabilities: {[MAIL]: {}}},
      archive: {name: "Archive", isReadOnly: true, accountCapabilities: {[MAIL]: {}}},
    }, apiUrl: `${server}/jmap/`,
    uploadUrl: `${server}/jmap/upload/{accountId}/`});
  await connecting;
  assert.equal(el("account").children[1].textContent, accountName);
  assert.equal(ui.requests.length, 1);
}

const boxes = {list: [
  {id: "inbox", name: mailboxName, totalEmails: 0, unreadEmails: 0, myRights: {mayAddItems: true}},
  {id: "other", name: "Other", totalEmails: 0, unreadEmails: 0, myRights: {mayAddItems: true}},
], notFound: []};

async function loadMailboxes(ui) {
  const {el} = ui;
  const count = ui.requests.length;
  el("account").value = "owner";
  el("account").emit("change");
  assert.equal(ui.requests.length, count);
  const loading = el("load-mailboxes").emit("click");
  await reply(ui, "Mailbox/get", boxes);
  await loading;
  assert.equal(el("mailbox").children[1].textContent, mailboxName);
  el("mailbox").value = "inbox";
  el("mailbox").emit("change");
}

function chooseFile(el) {
  el("message-file").value = "fixture.eml";
  el("message-file").files = [selected];
  el("message-file").emit("change");
  el("import-confirmed").checked = true;
  el("import-confirmed").emit("change");
  assert.equal(el("import").disabled, false);
}

test("owner consent and an active permission decision are both required", async t => {
  const {el, permissions, requests, window} = await open(t);
  await el("connect-form").emit("submit");
  assert.equal(permissions.length, 0);
  el("owner-confirmed").checked = true;
  const denied = el("connect-form").emit("submit");
  assert.equal(el("disconnect").disabled, true);
  assert.equal(el("password").value, "");
  permissions[0].resolve(false);
  await denied;
  assert.match(el("status").textContent, /not granted/);
  el("password").value = "synthetic-password";
  const pending = el("connect-form").emit("submit");
  window.emit("pagehide");
  permissions[1].resolve(true);
  await setImmediate();
  assert.equal(requests.length, 0);
  await pending;
  assert.equal(el("account").disabled, true);
  assert.equal(el("import").disabled, true);
  assert.match(el("status").textContent, /^Disconnected\./);
});

for (const stage of ["mailboxes", "upload", "readback"]) {
  test(`disconnect during ${stage} aborts the request and ignores its late response`, async t => {
    const ui = await open(t);
    const {el, requests} = ui;
    await connect(ui);
    let pending;
    if (stage === "mailboxes") {
      el("account").value = "owner";
      el("account").emit("change");
      pending = el("load-mailboxes").emit("click");
    } else {
      await loadMailboxes(ui);
      chooseFile(el);
      pending = el("import").emit("click");
      if (stage === "readback") {
        await reply(ui, "/jmap/upload/owner/", {accountId: "owner", blobId: "blob", size: selected.size});
        await reply(ui, "Email/import", {created: {selected: {id: "message"}}});
      }
    }
    await setImmediate();
    const count = requests.length;
    const signal = requests.at(-1).options.signal;
    assert.equal(signal.aborted, false);
    el("disconnect").emit("click");
    assert.equal(signal.aborted, true);
    if (stage === "mailboxes") await reply(ui, "Mailbox/get", boxes);
    if (stage === "upload") await reply(ui, "/jmap/upload/owner/", {accountId: "owner", blobId: "blob", size: selected.size});
    if (stage === "readback") await reply(ui, "Email/get", {list: [{id: "message", blobId: "stored",
      mailboxIds: {inbox: true}, size: selected.size}], notFound: []});
    await pending;
    assert.equal(requests.length, count);
    assert.equal(el("mailbox").children.length, 1);
    assert.equal(el("message-file").files.length, 0);
    assert.equal(el("import").disabled, true);
    assert.match(el("status").textContent, /^Disconnected\./);
  });
}

test("new inputs clear consent and an uncertain import is submitted only once", async t => {
  const ui = await open(t);
  const {el, requests} = ui;
  await connect(ui);
  await loadMailboxes(ui);
  chooseFile(el);
  el("account").value = "archive";
  el("account").emit("change");
  assert.equal(el("import-confirmed").checked, false);
  assert.equal(el("message-file").files.length, 0);
  await loadMailboxes(ui);
  for (const id of ["mailbox", "message-file"]) {
    chooseFile(el);
    if (id === "mailbox") el("mailbox").value = "other";
    else el("message-file").files = [new Blob(["A different message"])];
    el(id).emit("change");
    assert.equal(el("import-confirmed").checked, false);
    await el("import").emit("click");
    assert.equal(requests.length, 3);
  }
  chooseFile(el);
  const pending = el("import").emit("click");
  await el("import").emit("click");
  assert.equal(requests.length, 4);
  assert.strictEqual(requests.at(-1).options.body, selected);
  await reply(ui, "/jmap/upload/owner/", {accountId: "owner", blobId: "blob", size: selected.size});
  await reply(ui, "Email/import", {}, 503);
  await pending;
  assert.equal(requests.length, 5);
  assert.equal(el("message-file").files.length, 0);
  assert.equal(el("import").disabled, true);
  assert.match(el("status").textContent, /uncertain/);
});
