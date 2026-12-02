// SPDX-License-Identifier: GPL-3.0-only
import { VolparossaCooperativeCompute } from "./VolparossaCooperativeCompute.sys.mjs";
import { createVolparossaCooperativePanel } from "./VolparossaCooperativePanel.sys.mjs";
import { NativeComputeChannel } from "./native-channel.mjs";

const panel = createVolparossaCooperativePanel(document, document.getElementById("volparossa-mail-ai"), {
  connect: () => VolparossaCooperativeCompute.connectChannel(new NativeComputeChannel(browser.runtime)),
});
window.addEventListener("pagehide", () => panel.destroy(), { once: true });
