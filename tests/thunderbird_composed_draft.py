# SPDX-License-Identifier: GPL-3.0-only
"""Create the QA correspondence using Thunderbird's own compose and save commands."""
import base64
from email import policy
from email.parser import BytesParser
import re

from thunderbird_import_ui import CENTER, wait_for

SMTP_SUBJECT = "Ordinary Thunderbird delivery"
SMTP_BODY = "Ordinary mail from the existing Thunderbird account."
COMPOSE_WINDOW = 'const w=Services.wm.getMostRecentWindow("msgcompose"); '
REVIEW_WINDOW = 'const review=Services.wm.getMostRecentWindow("mail:3pane"); '
COMPOSE_REVIEW_WAIT = "Save this message in Local Folders → Drafts, then reopen the review from the compose toolbar."
SAVED_VERSION = "To include newer edits, save the draft and choose Review privately again from the compose toolbar."

COMPOSE = """
const {MailServices} = ChromeUtils.importESModule("resource:///modules/MailServices.sys.mjs");
let local;
try { local = MailServices.accounts.localFoldersServer; } catch {}
if (!local) MailServices.accounts.createLocalMailAccount();
const root = MailServices.accounts.localFoldersServer.rootFolder;
const folder = root.containsChildNamed("Drafts") ? root.getChildNamed("Drafts")
  : root.QueryInterface(Ci.nsIMsgLocalMailFolder).createLocalSubfolder("Drafts");
folder.setFlag(Ci.nsMsgFolderFlags.Drafts);
const server = MailServices.accounts.createIncomingServer("sender", "127.0.0.1", "pop3");
const identity = MailServices.accounts.createIdentity();
identity.email = "sender@example.test";
identity.fullName = "Synthetic Sender";
identity.draftsFolderURI = folder.URI;
identity.composeHtml = false;
const account = MailServices.accounts.createAccount();
account.incomingServer = server;
account.addIdentity(identity);
server.valid = true;
const file = Cc["@mozilla.org/file/local;1"].createInstance(Ci.nsIFile);
file.initWithPath(arguments[0]);
const attachment = Cc["@mozilla.org/messengercompose/attachment;1"].createInstance(Ci.nsIMsgAttachment);
attachment.url = Services.io.newFileURI(file).spec;
attachment.name = file.leafName;
attachment.contentType = "application/octet-stream";
const fields = Cc["@mozilla.org/messengercompose/composefields;1"].createInstance(Ci.nsIMsgCompFields);
fields.to = "owner@volparossa.test";
fields.subject = "Private peer acceptanc";
fields.body = "The recipient was offline.";
fields.addAttachment(attachment);
const params = Cc["@mozilla.org/messengercompose/composeparams;1"].createInstance(Ci.nsIMsgComposeParams);
params.type = Ci.nsIMsgCompType.New;
params.format = Ci.nsIMsgCompFormat.PlainText;
params.identity = identity;
params.composeFields = fields;
MailServices.compose.OpenComposeWindowWithParams(null, params);
return folder.URI;
"""

FOLDER = """
const {MailServices} = ChromeUtils.importESModule("resource:///modules/MailServices.sys.mjs");
const folder = MailServices.accounts.localFoldersServer.rootFolder.getChildNamed("Drafts");
"""

ORDINARY_COMPOSE = """
const {MailServices} = ChromeUtils.importESModule("resource:///modules/MailServices.sys.mjs");
const {AddonManager} = ChromeUtils.importESModule("resource://gre/modules/AddonManager.sys.mjs");
return AddonManager.getAddonByID(arguments[0]).then(addon => {
  if (!addon?.isActive) throw Error("paired mail add-on is inactive");
  const identity = MailServices.accounts.allIdentities.find(item => item.email === "sender@example.test");
  if (!identity) throw Error("original sender identity missing");
  const smtp = MailServices.outgoingServer.createServer("smtp");
  const address = smtp.QueryInterface(Ci.nsISmtpServer);
  address.hostname = "127.0.0.1";
  address.port = arguments[1];
  smtp.authMethod = Ci.nsMsgAuthMethod.none;
  smtp.socketType = Ci.nsMsgSocketType.plain;
  identity.smtpServerKey = smtp.key;
  identity.doFcc = false;
  const fields = Cc["@mozilla.org/messengercompose/composefields;1"].createInstance(Ci.nsIMsgCompFields);
  fields.to = arguments[2];
  fields.subject = arguments[3];
  fields.body = arguments[4];
  const params = Cc["@mozilla.org/messengercompose/composeparams;1"].createInstance(Ci.nsIMsgComposeParams);
  params.type = Ci.nsIMsgCompType.New;
  params.format = Ci.nsIMsgCompFormat.PlainText;
  params.identity = identity;
  params.composeFields = fields;
  MailServices.compose.OpenComposeWindowWithParams(null, params);
});
"""


def press_send(driver, screen, subject):
    coords = wait_for(lambda: driver.chrome("""
        const w=Services.wm.getMostRecentWindow("msgcompose");
        const button=w?.document.getElementById("button-send");
        if (!button || button.disabled || w.document.getElementById("msgSubject")?.value!==arguments[0]) return null;
        const r=button.getBoundingClientRect();
        return r.width && [(w.mozInnerScreenX+r.x+r.width/2)*w.devicePixelRatio,
                           (w.mozInnerScreenY+r.y+r.height/2)*w.devicePixelRatio];
    """, subject), 20)
    screen.click(*coords)


def send_in_composer(driver, screen, addon, port, recipient, *, ordinary_override=False):
    driver.chrome(ORDINARY_COMPOSE, addon, port, recipient, SMTP_SUBJECT, SMTP_BODY)
    press_send(driver, screen, SMTP_SUBJECT)
    if ordinary_override:
        wait_compose_review(driver, "preferred")
        wait_for(lambda: compose_review_page(driver, 'return !document.querySelector("#ordinary").hidden'))
        screen.click(*compose_review_page(driver, CENTER, "#ordinary"))
        wait_for(lambda: compose_review_page(driver, 'return document.querySelector("#ordinary").hidden'))
        close_compose_review(driver)
        press_send(driver, screen, SMTP_SUBJECT)
    wait_for(lambda: driver.chrome('return !Services.wm.getMostRecentWindow("msgcompose")'), 30)


def click_compose_review(driver, screen):
    driver.chrome(COMPOSE_WINDOW + "w?.focus();")
    coords = wait_for(lambda: driver.chrome(COMPOSE_WINDOW + """
        const button=w?.document.querySelector('[id$="-composeAction-toolbarbutton"]');
        if (!button || button.disabled) return null;
        const r=button.getBoundingClientRect();
        return r.width && [(w.mozInnerScreenX+r.x+r.width/2)*w.devicePixelRatio,
                           (w.mozInnerScreenY+r.y+r.height/2)*w.devicePixelRatio];
    """))
    screen.click(*coords)


def wait_compose_review(driver, mode="saved"):
    wait_for(lambda: driver.chrome(REVIEW_WINDOW + """
        const uri=review.document.getElementById("tabmail")?.currentTabInfo?.browser?.currentURI.spec;
        return Services.focus.activeWindow===review && uri?.startsWith("moz-extension:")
            && new URL(uri).searchParams.get("compose")===arguments[0];
    """, mode))


def compose_review_page(driver, code, *args):
    return driver.chrome(REVIEW_WINDOW + """
        const browser=review.document.getElementById("tabmail").currentTabInfo.browser;
        return browser.browsingContext.currentWindowGlobal.getActor("MarionetteCommands")
            .executeScript(arguments[0],arguments[1],{timeout:5000,newSandbox:true});
    """, code, list(args))


def close_compose_review(driver):
    driver.chrome(REVIEW_WINDOW + COMPOSE_WINDOW + "review.close(); w.focus();")


def allow_compose_review(driver, screen, observe_permission=None, *, prefer_paired=False):
    click_compose_review(driver, screen)
    wait_compose_review(driver, "permission")
    wait_for(lambda: compose_review_page(driver, 'return document.getElementById("send").textContent') == "Allow compose access")
    if observe_permission:
        observe_permission()
    screen.click(*compose_review_page(driver, CENTER, "#send"))
    allow = wait_for(lambda: driver.chrome(REVIEW_WINDOW + """
        const n=review.document.getElementById("addon-webext-permissions-notification");
        const button=n?.button || n?.querySelector(".popup-notification-primary-button");
        const r=button?.getBoundingClientRect();
        if (!r?.width || n.getAttribute("buttonlabel")!=="Allow") return null;
        const s=button.screenX;
        return Number.isFinite(s) && Number.isFinite(button.screenY)
            ? [(s+r.width/2)*review.devicePixelRatio,(button.screenY+r.height/2)*review.devicePixelRatio]
            : [(review.mozInnerScreenX+r.x+r.width/2)*review.devicePixelRatio,
               (review.mozInnerScreenY+r.y+r.height/2)*review.devicePixelRatio];
    """))
    screen.click(*allow)
    wait_for(lambda: compose_review_page(driver, 'return document.getElementById("status").textContent') == COMPOSE_REVIEW_WAIT)
    assert compose_review_page(driver, 'return document.getElementById("send").hidden')
    if prefer_paired:
        wait_for(lambda: compose_review_page(driver, 'return !document.querySelector("#prefer-paired").disabled'))
        screen.click(*compose_review_page(driver, CENTER, "#prefer-paired"))
        wait_for(lambda: compose_review_page(driver, 'const p=document.querySelector("#prefer-paired"); return p.checked && !p.disabled'))
    close_compose_review(driver)


def save_in_composer(driver, screen, attachment, *, prefer_paired=False):
    uri = driver.chrome(COMPOSE, str(attachment))
    expected_drafts = driver.chrome(FOLDER + "return folder.getTotalMessages(false)") + 1
    allow_compose_review(driver, screen, prefer_paired=prefer_paired)
    wait_for(lambda: driver.chrome(COMPOSE_WINDOW + """
        const field=w?.document.getElementById("msgSubject");
        if (field?.value!=="Private peer acceptanc" || Services.focus.activeWindow!==w) return false;
        field.focus();
        return w.document.activeElement===field;
    """))
    screen.press("End")
    screen.press("e")
    wait_for(lambda: driver.chrome(COMPOSE_WINDOW + 'return w?.document.getElementById("msgSubject").value==="Private peer acceptance"'))
    screen.key("Control_L", True)
    screen.press("s")
    screen.key("Control_L", False)
    wait_for(lambda: driver.chrome(FOLDER + 'return folder.getTotalMessages(false)===arguments[0]', expected_drafts), 20)
    click_compose_review(driver, screen)
    wait_compose_review(driver)
    wait_for(lambda: compose_review_page(driver, 'return document.getElementById("subject").textContent') == "Private peer acceptance")
    wait_for(lambda: compose_review_page(driver, 'return !document.getElementById("send").disabled'))
    assert compose_review_page(driver, 'return !document.getElementById("saved-version").hidden && '
                               'document.getElementById("saved-version").textContent===arguments[0]', SAVED_VERSION)
    close_compose_review(driver)
    if prefer_paired:
        press_send(driver, screen, "Private peer acceptance")
        wait_compose_review(driver, "preferred")
        wait_for(lambda: compose_review_page(driver, 'return !document.querySelector("#send").disabled'))
        assert compose_review_page(driver, 'return document.querySelector("#subject").textContent') == "Private peer acceptance"
        assert driver.chrome(COMPOSE_WINDOW + 'return !!w')
        close_compose_review(driver)
    screen.key("Control_L", True)
    screen.press("w")
    screen.key("Control_L", False)
    wait_for(lambda: driver.chrome(COMPOSE_WINDOW + 'return !w'))
    encoded = driver.chrome(FOLDER + """
      const {MsgHdrProcessor} = ChromeUtils.importESModule("resource:///modules/ExtensionMessages.sys.mjs");
      const matches = [...folder.messages].filter(header => header.mime2DecodedSubject === arguments[0]);
      if (matches.length !== 1) throw Error("saved native draft subject is missing or ambiguous");
      return new MsgHdrProcessor(matches[0]).getOriginalMessage().then(bytes=>btoa(bytes));
    """, "Private peer acceptance")
    stored = base64.b64decode(encoded, validate=True)
    head, separator, body = stored.partition(b"\r\n\r\n")
    assert separator and body
    # Independent expected MIME from the saved draft. Only store-private fields may disappear.
    private = rb"(?:X-Mozilla-(?:Status2?|Keys|Draft-Info|Identity-Key|Account-Key|Fcc|News-Host)|X-(?:Identity|Account)-Key|Fcc)"
    filtered, removed = re.subn(rb"(?im)^" + private + rb":[^\r\n]*\r\n(?:[ \t][^\r\n]*\r\n)*", b"", head + b"\r\n")
    assert removed and b"X-Mozilla-Draft-Info:".lower() in head.lower()
    expected = filtered + b"\r\n" + body
    parsed = BytesParser(policy=policy.default).parsebytes(expected)
    assert parsed["From"].addresses[0].addr_spec == "sender@example.test"
    assert parsed["To"].addresses[0].addr_spec == "owner@volparossa.test"
    assert parsed["Subject"] == "Private peer acceptance"
    assert parsed["Message-ID"] and parsed["Date"]
    assert not any(name.lower().startswith("x-mozilla-") for name in parsed.keys())
    assert b"mailbox://" not in expected and str(attachment.parent).encode() not in expected
    assert attachment.read_bytes() == next(parsed.iter_attachments()).get_payload(decode=True)
    assert "The recipient was offline." in parsed.get_body().get_content()
    return uri, expected
