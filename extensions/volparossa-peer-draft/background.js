// SPDX-License-Identifier: GPL-3.0-only
const draftPage = browser.runtime.getURL("draft.html");
const reviews = new Map();
const savedDrafts = new Map();
const ordinaryOnce = new Map();
const peerHost = "org.volparossa.peer_mail";
const reviewLimit = 32;
const reviewLifetime = 60_000;
let composeSaveEvent;
let beforeSendEvent;

async function openReview({selection, compose, sourceWindowId, ordinary}) {
  const page = new URL(draftPage);
  if (compose) page.searchParams.set("compose", compose);
  let key;
  if (selection || ordinary) {
    key = crypto.randomUUID();
    page.searchParams.set("review", key);
    if (reviews.size >= reviewLimit) reviews.delete(reviews.keys().next().value);
    reviews.set(key, {selection, url: page.href, expiresAt: Date.now() + reviewLifetime, compose, ordinary});
  }
  try {
    const windowId = compose ? (await browser.windows.create({type: "normal"})).id : sourceWindowId;
    return await browser.tabs.create({windowId, url: page.href});
  } catch (error) {
    reviews.delete(key);
    throw error;
  }
}

browser.browserAction.onClicked.addListener(async tab => {
  if (!Number.isSafeInteger(tab.id) || !Number.isSafeInteger(tab.windowId)) return;
  const list = await browser.mailTabs.getSelectedMessages(tab.id).catch(() => null);
  const selection = list && !list.id && list.messages.length === 1 ? draftIdentity(list.messages[0]) : null;
  return openReview({selection, sourceWindowId: tab.windowId});
});

function rememberSavedDraft(tab, save) {
  if (!Number.isSafeInteger(tab.id) || !["draft", "autoSave"].includes(save.mode)) return;
  savedDrafts.delete(tab.id);
  if (save.error || save.messages?.length !== 1) return;
  const [draft] = save.messages;
  if (!draft.folder?.specialUse?.includes("drafts")) return;
  const selection = draftIdentity(draft);
  if (!selection) return;
  if (savedDrafts.size >= reviewLimit) savedDrafts.delete(savedDrafts.keys().next().value);
  savedDrafts.set(tab.id, selection);
}

function watchComposeSaves() {
  const event = browser.compose?.onAfterSave;
  if (!composeSaveEvent && event) {
    event.addListener(rememberSavedDraft);
    composeSaveEvent = event;
  }
}

function watchBeforeSend() {
  const event = browser.compose?.onBeforeSend;
  if (!beforeSendEvent && event) {
    event.addListener(preferPaired);
    beforeSendEvent = event;
  }
}

function individualEnvelope(details) {
  const encryption = details.selectedEncryptionTechnology;
  if (details.newsgroups?.length || encryption?.encryptBody || encryption?.encryptSubject
      || encryption?.signMessage) return null;
  const recipients = [...(details.to ?? []), ...(details.cc ?? []), ...(details.bcc ?? [])];
  if (recipients.length !== 1 || typeof recipients[0] !== "string" || typeof details.from !== "string") return null;
  return {sender: details.from, recipient: recipients[0], identity: details.identityId};
}

async function preferPaired(tab, details) {
  const permit = ordinaryOnce.get(tab.id);
  ordinaryOnce.delete(tab.id);
  const envelope = individualEnvelope(details);
  if (!envelope) return;
  const envelopeKey = JSON.stringify(envelope);
  if (permit?.envelopeKey === envelopeKey && permit.expiresAt > Date.now()) return;

  let reviewMode = "route-unconfirmed";
  let selection;
  try {
    const preference = await browser.storage.local.get("preferPairedMail");
    if (preference.preferPairedMail !== true) return;
    if (details.isModified === false) {
      selection = savedDrafts.get(tab.id);
      if (!selection && details.type === "draft" && Number.isSafeInteger(details.relatedMessageId)) {
        selection = draftIdentity(await browser.messages.get(details.relatedMessageId));
      }
    }
    const addon_version = browser.runtime.getManifest().version;
    const route = await browser.runtime.sendNativeMessage(peerHost, {
      version: 1, operation: "classify_compose_route", addon_version,
      sender: envelope.sender, recipient: envelope.recipient,
    });
    if (route?.status === "ordinary_mail_required") {
      const local = await loadLocalDraft(selection);
      if (local.status !== "local_draft") return;
      const retained = await browser.runtime.sendNativeMessage(peerHost, {
        version: 1, operation: "review_selected_draft", addon_version, message: await encodeDraft(local.file),
      });
      if (retained?.status === "ordinary_mail_required") return;
      if (retained?.status === "existing_selection" || retained?.status === "ready_for_private_delivery") {
        reviewMode = "preferred";
      }
    } else if (route?.status === "prefer_paired") {
      reviewMode = "preferred";
    }
  } catch {
    reviewMode = "route-unconfirmed";
  }
  try {
    await openReview({selection, compose: reviewMode, ordinary: {tabId: tab.id, envelopeKey}});
  } catch {
    // Keep the compose window and let its toolbar reopen the review.
  }
  return {cancel: true};
}

browser.permissions.onAdded.addListener(({permissions}) => {
  if (!permissions?.includes("compose")) return;
  watchComposeSaves();
  watchBeforeSend();
});

browser.permissions.onRemoved.addListener(({permissions}) => {
  if (!permissions?.includes("compose")) return;
  savedDrafts.clear();
  ordinaryOnce.clear();
  for (const [key, review] of reviews) {
    if (review.compose) reviews.delete(key);
  }
  composeSaveEvent?.removeListener(rememberSavedDraft);
  composeSaveEvent = undefined;
  beforeSendEvent?.removeListener(preferPaired);
  beforeSendEvent = undefined;
});

browser.tabs.onRemoved.addListener(tabId => {
  savedDrafts.delete(tabId);
  ordinaryOnce.delete(tabId);
  for (const [key, review] of reviews) {
    if (review.ordinary?.tabId === tabId) reviews.delete(key);
  }
});
watchComposeSaves();
watchBeforeSend();

browser.composeAction.onClicked.addListener(tab => {
  if (!Number.isSafeInteger(tab.id)) return;
  watchComposeSaves();
  if (!composeSaveEvent) return openReview({compose: "permission"});
  return openReview({selection: savedDrafts.get(tab.id), compose: "saved"});
});

browser.runtime.onMessage.addListener((request, sender) => {
  const key = request?.review;
  const review = reviews.get(key);
  if (!review || sender.url !== review.url) return;
  if (review.expiresAt <= Date.now()) {
    reviews.delete(key);
    return Promise.resolve(null);
  }
  if (request.allowOrdinary && review.ordinary) {
    const {tabId, envelopeKey} = review.ordinary;
    if (ordinaryOnce.size >= reviewLimit) ordinaryOnce.delete(ordinaryOnce.keys().next().value);
    ordinaryOnce.set(tabId, {envelopeKey, expiresAt: Date.now() + reviewLifetime});
    reviews.delete(key);
    return Promise.resolve(true);
  }
  const selection = review.selection;
  if (review.ordinary) review.selection = null;
  else reviews.delete(key);
  return Promise.resolve(selection);
});

void browser.runtime.sendNativeMessage(peerHost, {
  version: 1,
  operation: "check_managed_health",
  addon_version: browser.runtime.getManifest().version,
}).catch(() => {});
