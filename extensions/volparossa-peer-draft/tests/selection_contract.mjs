// SPDX-License-Identifier: GPL-3.0-only
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import {runInNewContext} from "node:vm";

const source = name => readFileSync(new URL("../" + name, import.meta.url), "utf8");
const page = "moz-extension://volparossa-test/draft.html";
const folder = {id: "local-drafts", accountId: "local", specialUse: ["drafts"]};
const draft = {id: 41, folder, headerMessageId: "selected@example.test", author: "owner@example.test",
  recipients: ["peer@example.test"], ccList: [], bccList: [], subject: "Selected draft"};

function background(initial) {
  let click, receive, tick = 0, selection = initial, serial = 0;
  const calls = [];
  const api = {
    browserAction: {onClicked: {addListener: listener => { click = listener; }}},
    mailTabs: {getSelectedMessages: async () => {
      calls.push("selection");
      return selection;
    }},
    tabs: {create: async ({url}) => {
      calls.push("open");
      selection = {messages: [{...draft, id: 99}]};
      return url;
    }},
    runtime: {getURL: () => page, onMessage: {addListener: listener => { receive = listener; }}},
  };
  runInNewContext(source("background.js"), {
    browser: api, URL, crypto: {randomUUID: () => String(++serial)}, Date: {now: () => tick},
  });
  return {
    calls,
    open: () => click({id: 7}),
    advance: milliseconds => { tick += milliseconds; },
    read: (url, sender = url) => receive({review: new URL(url).searchParams.get("review")}, {url: sender}),
  };
}

async function preview(background, url, current) {
  const elements = new Map();
  for (const id of ["status", "send", "from", "to", "subject", "details"]) {
    elements.set(id, {disabled: true, hidden: true, textContent: "", addEventListener() {}});
  }
  const lookedUp = [];
  const reviewed = [];
  await runInNewContext(source("draft.mjs"), {
    browser: {
      runtime: {
        sendMessage: async () => background.read(url),
        sendNativeMessage: async (host, request) => {
          reviewed.push({host, ...request});
          return {status: "ready_for_private_delivery"};
        },
      },
      accounts: {get: async () => ({type: "none"})},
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

test("the review uses the selection from before opening the new tab", async () => {
  const state = background({messages: [draft]});
  const url = await state.open();
  assert.deepEqual(state.calls, ["selection", "open"]);
  const opened = await preview(state, url, draft);
  assert.deepEqual(opened.lookedUp, [draft.id]);
  assert.equal(opened.elements.get("subject").textContent, draft.subject);
  assert.equal(opened.elements.get("send").disabled, false);
  assert.deepEqual(opened.reviewed, [{host: "org.volparossa.peer_mail", version: 1,
    operation: "review_selected_draft", message: btoa("MIME of the selected draft")}]);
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
