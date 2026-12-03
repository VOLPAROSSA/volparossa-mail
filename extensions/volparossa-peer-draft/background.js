// SPDX-License-Identifier: GPL-3.0-only
const draftPage = browser.runtime.getURL("draft.html");
const reviews = new Map();
const reviewLimit = 32;
const reviewLifetime = 60_000;

browser.browserAction.onClicked.addListener(async tab => {
  if (!Number.isSafeInteger(tab.id)) return;
  const page = new URL(draftPage);
  const list = await browser.mailTabs.getSelectedMessages(tab.id).catch(() => null);
  if (!list || list.id || list.messages.length !== 1) {
    return browser.tabs.create({url: page.href});
  }
  const [draft] = list.messages;
  const key = crypto.randomUUID();
  page.searchParams.set("review", key);
  if (reviews.size >= reviewLimit) reviews.delete(reviews.keys().next().value);
  const selection = {id: draft.id, folderId: draft.folder?.id, headerMessageId: draft.headerMessageId};
  reviews.set(key, {selection, url: page.href, expiresAt: Date.now() + reviewLifetime});
  try {
    return await browser.tabs.create({url: page.href});
  } catch (error) {
    reviews.delete(key);
    throw error;
  }
});

browser.runtime.onMessage.addListener((request, sender) => {
  const review = reviews.get(request?.review);
  if (!review || sender.url !== review.url) return;
  reviews.delete(request.review);
  return Promise.resolve(review.expiresAt > Date.now() ? review.selection : null);
});
