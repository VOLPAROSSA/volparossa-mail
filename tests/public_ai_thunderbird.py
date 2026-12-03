# SPDX-License-Identifier: GPL-3.0-only

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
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
from public_ai_peer_trial import PeerObserver

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from smoke_thunderbird_stalwart import PREFERENCES, port_open, retire, stage_thunderbird
from thunderbird_import_ui import CENTER, FIELD, Display, Marionette, wait_for

ADDON = "volparossa-public-ai@volparossa.local"
PAIRED_ADDON = "volparossa-peer-draft@volparossa.local"
PAIRED_HOST = "org.volparossa.peer_mail"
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


@dataclass(frozen=True)
class PublicTrial:
    question: str
    context: str
    license: str

    @classmethod
    def read(cls, path: Path) -> "PublicTrial":
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 32_768:
            raise ValueError("invalid public trial fixture")
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict) or set(data) != {"question", "context", "license"}:
            raise ValueError("invalid public trial fields")
        for field, size in (("question", 512), ("context", 4096)):
            value = data[field]
            if not isinstance(value, str) or not value.strip() or "\0" in value or len(value.encode()) > size:
                raise ValueError("invalid public trial text")
        if data["license"] not in ("GPL-3.0-only", "CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0"):
            raise ValueError("invalid public trial license")
        return cls(**data)


FIXTURE = PublicTrial(QUESTION, TEXT, "CC0-1.0")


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


def exercise(driver: Marionette, display: Display, xpi: Path,
             trial: PublicTrial, observation: PeerObserver | socket.socket, paired_xpi: Path | None = None) -> dict:
    capabilities = driver.command("WebDriver:NewSession", capabilities={"alwaysMatch": {}})["capabilities"]
    assert capabilities["browserVersion"] == "157.0" and capabilities["moz:buildID"] == "20260928193122"
    driver.command("Marionette:SetContext", value="chrome")
    paired_button = f"button[extension='{PAIRED_ADDON}']"
    if paired_xpi is not None:
        assert driver.command("Addon:Install", path=str(paired_xpi), temporary=False) == PAIRED_ADDON
        wait_for(lambda: driver.chrome("return !!document.querySelector(arguments[0])", paired_button))
    assert driver.command("Addon:Install", path=str(xpi), temporary=False) == ADDON
    button = f"button[extension='{ADDON}']"
    wait_for(lambda: driver.chrome("return !!document.querySelector(arguments[0])", button))
    if paired_xpi is not None:
        assert driver.chrome("return !!document.querySelector(arguments[0])", paired_button)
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

    listener = observation if isinstance(observation, socket.socket) else None
    observer = observation if isinstance(observation, PeerObserver) else None
    receipt = {}
    for cancel in (False, True):
        for name, value in (("question", trial.question), ("context", trial.context), ("license", trial.license)):
            driver.page(FIELD, field(name), value)
        assert driver.page("return document.querySelector(arguments[0]).disabled", field("submit"))
        if listener is not None:
            assert not select.select([listener], [], [], 0)[0]
        if observer is not None and not cancel:
            observer.mark("pre-consent.json", "prefill_without_dispatch")
            wait_for(lambda: observer.authorized("authorize.json", "allow_explicit_public_submit"), 30)
        click("rights")
        assert driver.page("return document.querySelector(arguments[0]).disabled", field("submit"))
        click("consent")
        wait_for(lambda: not driver.page("return document.querySelector(arguments[0]).disabled", field("submit")))
        if observer is not None:
            click("submit")
            if cancel:
                wait_for(lambda: state() == "running")
                observer.mark("cancel-admitted.json", "public_cancel_target_admitted")
                wait_for(lambda: observer.authorized("cancel-authorize.json", "allow_scoped_public_cancel"), 90)
                click("cancel")
            def terminal_state() -> str | None:
                current = state()
                return current if current in ("complete", "incomplete", "error", "cancelled") else None

            terminal = wait_for(terminal_state, 2440)
            expected = "cancelled" if cancel else "complete"
            assert terminal == expected, f"Core-backed Mail trial ended in {terminal}"
        else:
            with ThreadPoolExecutor(max_workers=1) as pool:
                observed = pool.submit(broker, listener, cancel=cancel)
                click("submit")
                if cancel:
                    wait_for(lambda: state() == "running")
                    click("cancel")
                wait_for(lambda: state() == ("cancelled" if cancel else "complete"))
                observed.result(timeout=15)
        answer = driver.page("return document.querySelector(arguments[0]).textContent", field("answer"))
        task_id = driver.page("return document.querySelector(arguments[0]).dataset.taskId", PANEL)
        if not cancel:
            result = driver.page(
                "const data = document.querySelector(arguments[0]).dataset;"
                "return [Number(data.peerCount), Number(data.synthesisLevels), data.cleanupConfirmed === 'true'];", PANEL
            )
            peers, levels, cleanup = result
            assert answer.strip() and 1 <= peers <= 4 and 0 <= levels <= 16 and cleanup
            bindings = driver.page("return JSON.parse(document.querySelector(arguments[0]).dataset.publicResult)", PANEL)
            receipt = {"answer_sha256": hashlib.sha256(answer.encode()).hexdigest(),
                       "contributing_peers": peers, "synthesis_levels": levels, "cleanup_confirmed": True,
                       "first_task_id": task_id, "first_result": bindings}
            if observer is not None:
                observer.mark("result-received.json", "public_result_received")
                wait_for(lambda: observer.authorized("result-verified.json", "public_result_verified"), 45)
        else:
            assert answer == ""
            receipt["cancel_task_id"] = task_id
        if listener is not None:
            assert answer == ("" if cancel else ANSWER)
    driver.command("Addon:Uninstall", id=ADDON)
    if paired_xpi is not None:
        wait_for(lambda: not driver.chrome("return !!document.querySelector(arguments[0])", button))
        review_uri = driver.chrome("""
            const {ExtensionParent} = ChromeUtils.importESModule("resource://gre/modules/ExtensionParent.sys.mjs");
            return ExtensionParent.GlobalManager.getExtension(arguments[0]).getURL("draft.html");
        """, PAIRED_ADDON)
        display.click(*driver.chrome(CENTER, paired_button))
        wait_for(lambda: driver.chrome("""
            const uri = document.getElementById("tabmail")?.currentTabInfo?.browser?.currentURI.spec;
            if (!uri?.startsWith("moz-extension:")) return false;
            const page = new URL(uri);
            page.search = "";
            page.hash = "";
            return page.href === arguments[0];
        """, review_uri))
        wait_for(lambda: driver.page("return document.title === 'Send to a paired contact' && "
                                     "document.querySelector('#send')?.disabled === true"))
        receipt["paired_addon_coexists"] = True
    driver.command("Marionette:Quit", flags=["eAttemptQuit"])
    return receipt


def paired_registration(home: Path) -> tuple[bytes, Path]:
    directory = home / ".mozilla/native-messaging-hosts"
    return (directory / (PAIRED_HOST + ".json")).read_bytes(), (directory / (PAIRED_HOST + ".node")).readlink()


def run(archive: Path, xpi: Path, trial: PublicTrial = FIXTURE,
        core_socket: Path | None = None, observer: PeerObserver | None = None,
        install_root: Path = ROOT, paired_root: Path | None = None, paired_node: Path | None = None) -> dict:
    assert os.geteuid() != 0 and {name for _, name in socket.if_nameindex()} == {"lo"}
    assert (core_socket is None) == (observer is None)
    assert (paired_root is None) == (paired_node is None)
    pins = json.loads((ROOT / "third_party/thunderbird-extension-smoke.json").read_bytes())["runtime_inputs"]
    with tempfile.TemporaryDirectory(prefix="vp-ai-", dir="/tmp") as tmp, ExitStack() as cleanup:
        work = Path(tmp)
        stage_thunderbird(archive, work, pins)
        home, profile, runtime = (work / name for name in ("home", "profile", "runtime"))
        for path in (home, profile, runtime):
            path.mkdir(mode=0o700)
        endpoint = core_socket if core_socket is not None else work / "public.sock"
        if core_socket is None:
            listener = cleanup.enter_context(socket.socket(socket.AF_UNIX))
            listener.bind(str(endpoint))
            endpoint.chmod(0o600)
            listener.listen(1)
            listener.settimeout(12)
            observation = listener
        else:
            observation = observer
        env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
                   XDG_RUNTIME_DIR=str(runtime), DISPLAY=":143", MOZ_CRASHREPORTER_DISABLE="1")
        paired_xpi = None
        paired_before = None
        if paired_root is not None and paired_node is not None:
            paired_xpi = (paired_root / "volparossa-peer-draft.xpi").resolve(strict=True)
            subprocess.run(["python3", "-B", paired_root / "scripts/peer_draft_install.py", "register",
                            "--node", paired_node], env=env, stdout=subprocess.DEVNULL, check=True, timeout=10)
            paired_before = paired_registration(home)
            assert json.loads(paired_before[0])["allowed_extensions"] == [PAIRED_ADDON]
            assert paired_before[1] == paired_node.resolve(strict=True)
        subprocess.run(["python3", "-B", install_root / "scripts/public_compute_install.py", "register",
                        "--socket", endpoint], env=env, stdout=subprocess.DEVNULL, check=True, timeout=10)
        if paired_before is not None:
            assert paired_registration(home) == paired_before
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
            receipt = exercise(Marionette(stream), display, xpi, trial, observation, paired_xpi)
        assert thunderbird.wait(timeout=25) == 0 and not port_open(2828)
        if paired_before is not None:
            assert paired_registration(home) == paired_before
            receipt["paired_native_registration_preserved"] = True
    assert not work.exists()
    return {"passed": True, "broker": "core-public-service" if core_socket is not None else "synthetic-public-wire-fixture",
            "native_answer": True, "profile_removed": True, "xpi_sha256": hashlib.sha256(xpi.read_bytes()).hexdigest(),
            "question_sha256": hashlib.sha256(trial.question.encode()).hexdigest(),
            "context_sha256": hashlib.sha256(trial.context.encode()).hexdigest(),
            "no_unapproved_connection": core_socket is None, "native_cancel": True,
            "real_peer_execution": False, **receipt}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", required=True, type=Path)
    install = parser.add_mutually_exclusive_group(required=True)
    install.add_argument("--xpi", type=Path)
    install.add_argument("--bundle-root", type=Path)
    parser.add_argument("--core-socket", type=Path)
    parser.add_argument("--public-fixture", type=Path)
    parser.add_argument("--observer-directory", type=Path)
    parser.add_argument("--paired-bundle-root", type=Path)
    parser.add_argument("--paired-node", type=Path)
    args = parser.parse_args()
    inputs = (args.core_socket, args.public_fixture, args.observer_directory)
    if any(value is not None for value in inputs) and not all(value is not None for value in inputs):
        parser.error("--core-socket, --public-fixture and --observer-directory are required together")
    if (args.paired_bundle_root is None) != (args.paired_node is None):
        parser.error("--paired-bundle-root and --paired-node are required together")
    trial = FIXTURE if args.public_fixture is None else PublicTrial.read(args.public_fixture)
    observer = None if args.observer_directory is None else PeerObserver(args.observer_directory)
    install_root = ROOT if args.bundle_root is None else args.bundle_root.resolve(strict=True)
    xpi = args.xpi or install_root / "volparossa-public-ai.xpi"
    receipt = run(args.archive.resolve(strict=True), xpi.resolve(strict=True),
                  trial, args.core_socket, observer, install_root,
                  args.paired_bundle_root.resolve(strict=True) if args.paired_bundle_root else None, args.paired_node)
    if args.bundle_root is not None:
        receipt["installed_from_bundle"] = True
    print(json.dumps(receipt, sort_keys=True))
