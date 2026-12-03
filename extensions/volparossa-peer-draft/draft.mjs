// SPDX-License-Identifier: GPL-3.0-only
const status = document.getElementById("status");
const send = document.getElementById("send");
const ordinary = document.getElementById("ordinary");
const prefer = document.getElementById("prefer-paired");
const reviewPage = new URL(location.href);
const compose = reviewPage.searchParams.get("compose");
const routeReview = compose === "preferred" || compose === "route-unconfirmed";
const review = reviewPage.searchParams.get("review");
const host = "org.volparossa.peer_mail";
const addonVersion = browser.runtime.getManifest().version;
const refusals = new Map([
  ["ordinary_mail_required", "This draft has no matching paired sender and recipient. You can choose ordinary mail in Thunderbird."],
  ["attachment_unavailable", "Attach the original file in Thunderbird, save the draft, and select it again."],
  ["message_too_large", "The encrypted message exceeds 4 MiB. Reduce the message or its attachments and save the draft again."],
]);
let message;
let alreadyAttempted = false;

async function showDraft() {
  if (!review) return;
  const selected = await browser.runtime.sendMessage({review}).catch(() => null);
  const local = await loadLocalDraft(selected);
  if (local.status === "no_local_draft") return;
  if (local.status === "single_recipient_required") {
    status.textContent = "Private delivery requires one recipient.";
    return;
  }
  if (local.status === "message_too_large") {
    status.textContent = "The draft exceeds the private delivery size limit.";
    return;
  }
  const {draft, recipient, file} = local;
  document.getElementById("from").textContent = draft.author;
  document.getElementById("to").textContent = recipient;
  document.getElementById("subject").textContent = draft.subject || "(No subject)";
  document.getElementById("details").hidden = false;
  if (compose === "saved" || routeReview) document.getElementById("saved-version").hidden = false;
  status.textContent = "Checking the paired address for this saved draft…";
  const encoded = await encodeDraft(file);
  const reply = await browser.runtime.sendNativeMessage(host,
    {version: 1, operation: "review_selected_draft", message: encoded, addon_version: addonVersion});
  if (reply?.status === "existing_selection") {
    alreadyAttempted = true;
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

async function sendDraft() {
  if (!message || send.disabled) return;
  send.disabled = true;
  ordinary.hidden = true;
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
prefer.disabled = true;
void browser.storage.local.get("preferPairedMail").then(settings => {
  prefer.checked = settings.preferPairedMail === true;
  prefer.disabled = false;
}).catch(() => {
  prefer.disabled = true;
});
prefer.addEventListener("change", async () => {
  const enabled = prefer.checked;
  prefer.disabled = true;
  try {
    const granted = !enabled || await browser.permissions.request({permissions: ["compose"]});
    prefer.checked = enabled && granted;
    await browser.storage.local.set({preferPairedMail: prefer.checked});
  } catch {
    prefer.checked = !enabled;
    status.textContent = "Could not change the paired delivery preference.";
  } finally {
    prefer.disabled = false;
  }
});

ordinary.addEventListener("click", async () => {
  ordinary.disabled = true;
  send.disabled = true;
  const allowed = await browser.runtime.sendMessage({review, allowOrdinary: true}).catch(() => false);
  message = undefined;
  ordinary.hidden = true;
  status.textContent = allowed
    ? "Return to the same composer and press Send within one minute to use ordinary mail."
    : "The ordinary send permission expired. Press Send from the composer to choose again.";
});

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
  status.textContent = routeReview
    ? (compose === "preferred" ? "This address has a paired route. " : "Mail could not verify the paired route. ") + savePrompt
    : compose === "saved" ? savePrompt : "Select one saved draft in the Drafts folder under Local Folders.";
  send.addEventListener("click", sendDraft);
  showDraft().catch(() => {
    status.textContent = "Could not check the selected draft. Check the local mail service and reopen this draft.";
  }).finally(() => {
    ordinary.hidden = !routeReview || alreadyAttempted;
  });
}
