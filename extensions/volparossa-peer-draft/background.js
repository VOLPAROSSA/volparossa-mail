// SPDX-License-Identifier: GPL-3.0-only
const draftPage = browser.runtime.getURL("draft.html");
const reviews = new Map();
const savedDrafts = new Map();
const reviewLimit = 32;
const reviewLifetime = 60_000;
let composeSaveEvent;

function draftIdentity(draft) {
  if (!Number.isSafeInteger(draft?.id) || typeof draft.folder?.id !== "string"
      || typeof draft.headerMessageId !== "string") return null;
  return {id: draft.id, folderId: draft.folder.id, headerMessageId: draft.headerMessageId};
}

async function openReview(selection, compose, sourceWindowId) {
  const page = new URL(draftPage);
  if (compose) page.searchParams.set("compose", compose);
  let key;
  if (selection) {
    key = crypto.randomUUID();
    page.searchParams.set("review", key);
    if (reviews.size >= reviewLimit) reviews.delete(reviews.keys().next().value);
    reviews.set(key, {selection, url: page.href, expiresAt: Date.now() + reviewLifetime, compose});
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
  return openReview(selection, null, tab.windowId);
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

browser.permissions.onAdded.addListener(({permissions}) => {
  if (permissions?.includes("compose")) watchComposeSaves();
});

browser.permissions.onRemoved.addListener(({permissions}) => {
  if (!permissions?.includes("compose")) return;
  savedDrafts.clear();
  for (const [key, review] of reviews) {
    if (review.compose) reviews.delete(key);
  }
  composeSaveEvent?.removeListener(rememberSavedDraft);
  composeSaveEvent = undefined;
});

browser.tabs.onRemoved.addListener(tabId => savedDrafts.delete(tabId));
watchComposeSaves();

browser.composeAction.onClicked.addListener(tab => {
  if (!Number.isSafeInteger(tab.id)) return;
  watchComposeSaves();
  if (!composeSaveEvent) return openReview(null, "permission");
  return openReview(savedDrafts.get(tab.id), "saved");
});

browser.runtime.onMessage.addListener((request, sender) => {
  const review = reviews.get(request?.review);
  if (!review || sender.url !== review.url) return;
  reviews.delete(request.review);
  return Promise.resolve(review.expiresAt > Date.now() ? review.selection : null);
});

void browser.runtime.sendNativeMessage("org.volparossa.peer_mail", {
  version: 1,
  operation: "check_managed_health",
  addon_version: browser.runtime.getManifest().version,
}).catch(() => {});
