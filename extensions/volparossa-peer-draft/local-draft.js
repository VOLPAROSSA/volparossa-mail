// SPDX-License-Identifier: GPL-3.0-only
const maxStoredDraftBytes = 4 * 1024 * 1024 + 65536;

function draftIdentity(draft) {
  if (!Number.isSafeInteger(draft?.id) || typeof draft.folder?.id !== "string"
      || typeof draft.headerMessageId !== "string") return null;
  return {id: draft.id, folderId: draft.folder.id, headerMessageId: draft.headerMessageId};
}

async function loadLocalDraft(selection) {
  if (!selection) return {status: "no_local_draft"};
  const draft = await browser.messages.get(selection.id);
  if (draft?.id !== selection.id || draft.folder?.id !== selection.folderId
      || draft.headerMessageId !== selection.headerMessageId
      || !draft.folder.specialUse?.includes("drafts") || !draft.folder.accountId) {
    return {status: "no_local_draft"};
  }
  const account = await browser.accounts.get(draft.folder.accountId, false);
  if (account.type !== "none") return {status: "no_local_draft"};
  const recipients = [...draft.recipients, ...draft.ccList, ...draft.bccList];
  if (recipients.length !== 1) return {status: "single_recipient_required"};
  const file = await browser.messages.getRaw(draft.id, {data_format: "File", decrypt: false});
  if (!file.size || file.size > maxStoredDraftBytes) return {status: "message_too_large"};
  return {status: "local_draft", draft, recipient: recipients[0], file};
}

async function encodeDraft(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  const parts = [];
  for (let offset = 0; offset < bytes.length; offset += 16384) {
    parts.push(String.fromCharCode(...bytes.subarray(offset, offset + 16384)));
  }
  return btoa(parts.join(""));
}
