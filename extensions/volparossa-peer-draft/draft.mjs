// SPDX-License-Identifier: GPL-3.0-only
const status = document.getElementById("status");
const send = document.getElementById("send");
const reviewPage = new URL(location.href);
const compose = reviewPage.searchParams.get("compose");
const maxStoredBytes = 4 * 1024 * 1024 + 65536;
const host = "org.volparossa.peer_mail";
const addonVersion = browser.runtime.getManifest().version;
const refusals = new Map([
  ["ordinary_mail_required", "This draft has no matching paired sender and recipient. You can choose ordinary mail in Thunderbird."],
  ["attachment_unavailable", "Attach the original file in Thunderbird, save the draft, and select it again."],
  ["message_too_large", "The encrypted message exceeds 4 MiB. Reduce the message or its attachments and save the draft again."],
]);
let message;

async function showDraft() {
  const review = reviewPage.searchParams.get("review");
  if (!review) return;
  const selected = await browser.runtime.sendMessage({review}).catch(() => null);
  if (!Number.isSafeInteger(selected?.id) || typeof selected.folderId !== "string") return;
  const draft = await browser.messages.get(selected.id).catch(() => null);
  if (draft?.id !== selected.id || draft.folder?.id !== selected.folderId
      || draft.headerMessageId !== selected.headerMessageId) return;
  if (!draft.folder?.specialUse?.includes("drafts") || !draft.folder.accountId) return;
  const account = await browser.accounts.get(draft.folder.accountId, false);
  if (account.type !== "none") return;
  const recipients = [...draft.recipients, ...draft.ccList, ...draft.bccList];
  if (recipients.length !== 1) {
    status.textContent = "Private delivery requires one recipient.";
    return;
  }
  const file = await browser.messages.getRaw(draft.id, {data_format: "File", decrypt: false});
  if (!file.size || file.size > maxStoredBytes) {
    status.textContent = "The draft exceeds the private delivery size limit.";
    return;
  }
  document.getElementById("from").textContent = draft.author;
  document.getElementById("to").textContent = recipients[0];
  document.getElementById("subject").textContent = draft.subject || "(No subject)";
  document.getElementById("details").hidden = false;
  if (compose === "saved") document.getElementById("saved-version").hidden = false;
  status.textContent = "Checking the paired address for this saved draft…";
  const encoded = base64(new Uint8Array(await file.arrayBuffer()));
  const reply = await browser.runtime.sendNativeMessage(host,
    {version: 1, operation: "review_selected_draft", message: encoded, addon_version: addonVersion});
  if (reply?.status === "existing_selection") {
    status.textContent = "You already chose to send this saved draft privately. Check or resume the original delivery.";
    send.textContent = "Check private delivery";
  } else if (reply?.status === "ready_for_private_delivery") {
    status.textContent = "The recipient is paired. Send this saved version, including its attachments, into private custody.";
  } else {
    status.textContent = refusals.get(reply?.status) ?? "Could not check the paired address. Check the local mail service and reopen this draft.";
    return;
  }
  message = encoded;
  send.disabled = false;
}

function base64(bytes) {
  const parts = [];
  for (let offset = 0; offset < bytes.length; offset += 16384) {
    parts.push(String.fromCharCode(...bytes.subarray(offset, offset + 16384)));
  }
  return btoa(parts.join(""));
}

async function sendDraft() {
  if (!message || send.disabled) return;
  send.disabled = true;
  status.textContent = "Requesting custody from both providers…";
  try {
    const reply = await browser.runtime.sendNativeMessage(host,
      {version: 1, operation: "send_selected_draft", message, addon_version: addonVersion});
    if (reply.status === "in_custody" && reply.confirmed_providers === 2 && /^[0-9a-f]{64}$/.test(reply.message_id)) {
      status.textContent = "Both providers have the message for the recipient.";
      message = undefined;
      return;
    }
    if (refusals.has(reply.status)) {
      status.textContent = refusals.get(reply.status);
      message = undefined;
      return;
    }
    status.textContent = "Custody is unconfirmed. Retry this same saved draft to check the original delivery.";
  } catch {
    status.textContent = "The local mail service did not confirm custody. Check the service and retry this draft.";
  }
  send.disabled = false;
}

const savePrompt = "Save this message in Local Folders → Drafts, then reopen the review from the compose toolbar.";
if (compose === "permission") {
  status.textContent = "Allow compose access to review drafts from the compose toolbar.";
  send.textContent = "Allow compose access";
  send.disabled = false;
  send.addEventListener("click", async () => {
    send.disabled = true;
    const granted = await browser.permissions.request({permissions: ["compose"]}).catch(() => false);
    if (granted) {
      status.textContent = savePrompt;
      send.hidden = true;
    } else {
      status.textContent = "Compose access was declined. You can also review a draft from Local Folders.";
      send.disabled = false;
    }
  });
} else {
  status.textContent = compose === "saved" ? savePrompt : "Select one saved draft in the Drafts folder under Local Folders.";
  send.addEventListener("click", sendDraft);
  showDraft().catch(() => {
    status.textContent = "Could not check the selected draft. Check the local mail service and reopen this draft.";
  });
}
