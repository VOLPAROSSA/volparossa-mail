# SPDX-License-Identifier: GPL-3.0-only

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile

from test_public_compute_host import frame, read_frame

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from smoke_thunderbird_stalwart import PREFERENCES, port_open, retire, stage_thunderbird
from thunderbird_import_ui import CENTER, FIELD, Display, Marionette, wait_for

ADDON = "volparossa-public-ai@volparossa.local"
PANEL = "#volparossa-cooperative-compute"
QUESTION = "Summarize this public example."
TEXT = "The public garden opens on Sundays."
ANSWER = "The garden opens on Sundays."
CAPS = {
    "visibility": "public_cooperative", "network_access": True, "private_data_supported": False,
    "public_cache": True, "training": False, "cloud_fallback": False, "max_question_bytes": 512,
    "max_context_bytes": 4096, "max_request_bytes": 32768, "max_response_bytes": 65536,
    "execution_slots": 1, "max_connections": 8, "retained_public_receipts": True,
    "remote_erasure_guaranteed": False, "model_execution_proven": False, "quarantined": False,
    "max_seconds": 30, "max_task_seconds": 30, "model_profile": "public-interface-fixture",
}
KEYS = ["a" * 64, "b" * 64]
RESULT = {
    "cleanup": {"complete": True}, "remote_cleanup_confirmed": True, "retained_public_receipts": True,
    "model_answer_correctness_proven": False, "semantic_completeness_proven": False,
    "output": {"text": ANSWER}, "answer_complete": True, "execution_complete": True,
    "answer_status": "complete", "provider_keys": KEYS, "selected_provider_keys": KEYS,
    "joining": "hierarchical_peer_synthesis", "package_count": 1, "total_parts": 3,
    "synthesis_levels": 1, "source_manifest_id": "c" * 64,
}


def broker(listener: socket.socket, *, cancel: bool) -> None:
    with listener.accept()[0] as connection:
        connection.settimeout(12)
        hello = read_frame(connection.recv, ">")
        assert hello["operation"] == {"type": "capabilities"}
        connection.sendall(frame({"version": 1, "id": hello["id"],
                                  "event": "capabilities", "capabilities": CAPS}, ">"))
        task = read_frame(connection.recv, ">")
        assert task["operation"] == {
            "type": "submit", "question": QUESTION, "context": TEXT, "license": "CC0-1.0",
            "public_content": True, "rights_confirmed": True,
        }
        event = {"version": 1, "id": task["id"]}
        connection.sendall(frame({**event, "event": "admitted"}, ">"))
        if cancel:
            request = read_frame(connection.recv, ">")
            assert request["operation"] == {"type": "cancel", "task_id": task["id"]}
            connection.sendall(frame({"version": 1, "id": request["id"], "event": "cancel_requested",
                                      "task_id": task["id"]}, ">"))
            connection.sendall(frame({**event, "event": "error", "code": "cancelled"}, ">"))
        else:
            connection.sendall(frame({**event, "event": "result", "result": RESULT}, ">"))
        assert connection.recv(1) == b""


def exercise(driver: Marionette, display: Display, xpi: Path, listener: socket.socket) -> None:
    capabilities = driver.command("WebDriver:NewSession", capabilities={"alwaysMatch": {}})["capabilities"]
    assert capabilities["browserVersion"] == "157.0" and capabilities["moz:buildID"] == "20260928193122"
    driver.command("Marionette:SetContext", value="chrome")
    assert driver.command("Addon:Install", path=str(xpi), temporary=False) == ADDON
    button = f"button[extension='{ADDON}']"
    wait_for(lambda: driver.chrome("return !!document.querySelector(arguments[0])", button))
    if driver.chrome("return document.elementFromPoint(850,20)?.tagName.toLowerCase()==='account-hub-container'"):
        display.click(938, 206)
    display.click(*driver.chrome(CENTER, button))
    wait_for(lambda: driver.chrome("return document.getElementById('tabmail')?.currentTabInfo?.browser?"
                                   ".currentURI.spec.startsWith('moz-extension:')"))
    wait_for(lambda: driver.page("return !!document.querySelector(arguments[0])", PANEL))

    def field(name: str) -> str:
        return "#volparossa-public-" + name

    def click(name: str) -> None:
        display.click(*driver.page(CENTER, field(name)))

    def state() -> str:
        return driver.page("return document.querySelector(arguments[0]).dataset.state", PANEL)

    for cancel in (False, True):
        for name, value in (("question", QUESTION), ("context", TEXT), ("license", "CC0-1.0")):
            driver.page(FIELD, field(name), value)
        assert driver.page("return document.querySelector(arguments[0]).disabled", field("submit"))
        assert not select.select([listener], [], [], 0)[0]
        click("rights")
        assert driver.page("return document.querySelector(arguments[0]).disabled", field("submit"))
        click("consent")
        wait_for(lambda: not driver.page("return document.querySelector(arguments[0]).disabled", field("submit")))
        with ThreadPoolExecutor(max_workers=1) as pool:
            observed = pool.submit(broker, listener, cancel=cancel)
            click("submit")
            if cancel:
                wait_for(lambda: state() == "running")
                click("cancel")
            wait_for(lambda: state() == ("cancelled" if cancel else "complete"))
            observed.result(timeout=15)
        assert driver.page("return document.querySelector(arguments[0]).textContent", field("answer")) == (
            "" if cancel else ANSWER
        )
    driver.command("Addon:Uninstall", id=ADDON)
    driver.command("Marionette:Quit", flags=["eAttemptQuit"])


def run(archive: Path, xpi: Path) -> dict:
    assert os.geteuid() != 0 and {name for _, name in socket.if_nameindex()} == {"lo"}
    pins = json.loads((ROOT / "third_party/thunderbird-extension-smoke.json").read_bytes())["runtime_inputs"]
    with tempfile.TemporaryDirectory(prefix="vp-ai-", dir="/tmp") as tmp, ExitStack() as cleanup:
        work = Path(tmp)
        stage_thunderbird(archive, work, pins)
        home, profile, runtime = (work / name for name in ("home", "profile", "runtime"))
        for path in (home, profile, runtime):
            path.mkdir(mode=0o700)
        endpoint = work / "public.sock"
        listener = cleanup.enter_context(socket.socket(socket.AF_UNIX))
        listener.bind(str(endpoint))
        endpoint.chmod(0o600)
        listener.listen(1)
        listener.settimeout(12)
        env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
                   XDG_RUNTIME_DIR=str(runtime), DISPLAY=":143", MOZ_CRASHREPORTER_DISABLE="1")
        subprocess.run(["python3", "-B", ROOT / "scripts/public_compute_install.py", "register",
                        "--socket", endpoint], env=env, stdout=subprocess.DEVNULL, check=True, timeout=10)
        (profile / "user.js").write_text("".join(f"user_pref({json.dumps(key)}, {json.dumps(value)});\n"
                                               for key, value in PREFERENCES.items()))

        def launch(args: list[str | Path]) -> subprocess.Popen:
            child = subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
            def stop() -> None:
                assert retire(child)
            cleanup.callback(stop)
            return child

        launch(["/usr/bin/Xvfb", ":143", "-screen", "0", "1280x960x24", "-nolisten", "tcp"])
        wait_for(lambda: Path("/tmp/.X11-unix/X143").exists())
        thunderbird = launch(["dbus-run-session", "--", work / "thunderbird/thunderbird",
                              "--no-remote", "--profile", profile, "--marionette", "--remote-allow-system-access"])
        wait_for(lambda: port_open(2828), 35)
        with socket.create_connection(("127.0.0.1", 2828), timeout=20) as port, port.makefile("rwb") as stream:
            os.environ["DISPLAY"] = env["DISPLAY"]
            display = Display()
            cleanup.callback(display.x.XCloseDisplay, display.display)
            exercise(Marionette(stream), display, xpi, listener)
        assert thunderbird.wait(timeout=25) == 0 and not port_open(2828)
    assert not work.exists()
    return {"passed": True, "broker": "synthetic-public-wire-fixture", "real_peer_execution": False,
            "no_unapproved_connection": True, "native_answer": True, "native_cancel": True,
            "profile_removed": True, "xpi_sha256": hashlib.sha256(xpi.read_bytes()).hexdigest()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--xpi", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.archive.resolve(strict=True), args.xpi.resolve(strict=True)), sort_keys=True))
