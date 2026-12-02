// SPDX-License-Identifier: GPL-3.0-only
browser.browserAction.onClicked.addListener(() => browser.tabs.create({
  url: browser.runtime.getURL("index.html"),
}));
