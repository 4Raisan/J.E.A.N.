"""Focused regression tests for tools/jean-desktop (Items 1, 5, 7, 15, 16)."""

import ctypes
import errno
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import queue
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import audio_meter
import barge_in
import config_editor
import desktop_panels
import gemini_listening
import model_settings
import voice_bench
import windows_controls
import workspace_trash

from PyQt6.QtWidgets import QApplication, QMessageBox


def load_jean_desktop():
    spec = importlib.util.spec_from_file_location("jean_desktop_mod", HERE / "jean-desktop.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


JEAN_DESKTOP = load_jean_desktop()


class FakeGeminiConnection:
    """Fake BidiGenerateContent websocket that emits chunks before and after activityEnd."""

    def __init__(self, pre_end_chunks, post_end_chunks, *, send_turn_complete=True):
        self.pre_end_chunks = list(pre_end_chunks)
        self.post_end_chunks = list(post_end_chunks)
        self.send_turn_complete = send_turn_complete
        self.sent = []
        self.incoming = queue.Queue()
        self.activity_ended = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def send(self, payload):
        message = json.loads(payload)
        self.sent.append(message)
        if "setup" in message:
            self.incoming.put(json.dumps({"setupComplete": {}}))
        elif "realtimeInput" in message:
            rt = message["realtimeInput"]
            if "audio" in rt and self.pre_end_chunks:
                chunk = self.pre_end_chunks.pop(0)
                self.incoming.put(json.dumps({
                    "serverContent": {"inputTranscription": {"text": chunk}},
                }))
            elif "activityEnd" in rt:
                self.activity_ended = True
                while self.pre_end_chunks:
                    chunk = self.pre_end_chunks.pop(0)
                    self.incoming.put(json.dumps({
                        "serverContent": {"inputTranscription": {"text": chunk}},
                    }))
                for chunk in self.post_end_chunks:
                    self.incoming.put(json.dumps({
                        "serverContent": {"inputTranscription": {"text": chunk}},
                    }))
                if self.send_turn_complete:
                    self.incoming.put(json.dumps({
                        "serverContent": {"turnComplete": True},
                    }))

    def recv(self, timeout=None):
        try:
            return self.incoming.get(timeout=timeout or 0.01)
        except queue.Empty as exc:
            raise TimeoutError("timed out") from exc


class DesktopRegressionTests(unittest.TestCase):
    def test_wake_opens_capture_without_waiting_for_speech_playback(self):
        overlay = mock.Mock()
        proc = overlay.wake_proc
        proc.readAllStandardOutput.return_value = b"READY\nWAKE\n"
        proc.readAllStandardError.return_value = b""
        overlay._closing = False
        overlay.wake_approval = None
        overlay._wake_idle.return_value = True
        for started in (True, False):
            overlay.voice_turn = object() if started else None
            overlay.wake_proc = proc
            JEAN_DESKTOP.Overlay._wake_finished(overlay, proc, 0)
            overlay._start_capture.assert_called_once_with(conversational=True)
            overlay._start_capture.reset_mock()
            self.assertEqual(overlay.voice_session, started)
            overlay._speak_async.assert_not_called()

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "app", None) is not None:
            cls.app.closeAllWindows()
            cls.app.processEvents()
        deadline = time.monotonic() + 1.5
        for th in list(threading.enumerate()):
            if th is threading.current_thread() or not th.is_alive():
                continue
            remaining = deadline - time.monotonic()
            if remaining > 0:
                th.join(timeout=remaining)
        if getattr(cls, "app", None) is not None:
            cls.app.processEvents()

    def test_1_gemini_live_preserves_chunks_before_and_after_activity_end(self):
        fake = FakeGeminiConnection(
            pre_end_chunks=["Jean,", "open "],
            post_end_chunks=["Spotify", " and play jazz"],
        )
        live = gemini_listening.Listening(
            gemini_listening.MODEL,
            "AIza-dummy-test-key",
            connect=lambda *args, **kwargs: fake,
        )
        live.chunks.put("AAAA")
        live.chunks.put("BBBB")
        live.ended.set()
        transcript = live.result.result(timeout=5)
        self.assertEqual(transcript, "Jean, open Spotify and play jazz")
        self.assertTrue(fake.activity_ended)

        # Also verify when all chunks arrive before activityEnd and turnComplete arrives after.
        fake_pre_only = FakeGeminiConnection(
            pre_end_chunks=["Open PowerShell"],
            post_end_chunks=[],
        )
        live_pre = gemini_listening.Listening(
            gemini_listening.MODEL,
            "AIza-dummy-test-key",
            connect=lambda *args, **kwargs: fake_pre_only,
        )
        live_pre.chunks.put("AAAA")
        live_pre.ended.set()
        self.assertEqual(live_pre.result.result(timeout=5), "Open PowerShell")

    def test_gemini_transcribe_finalizes_without_turn_complete(self):
        fake = FakeGeminiConnection([], ["Open", " YouTube"], send_turn_complete=False)
        live = gemini_listening.Listening(
            gemini_listening.MODEL, "dummy", connect=lambda *args, **kwargs: fake,
        )
        live.ended.set()
        self.assertEqual(live.result.result(timeout=2), "Open YouTube")

    def test_5_delete_request_routing_strips_wake_address_and_requires_file_or_folder(self):
        self.assertEqual(
            JEAN_DESKTOP.trash_request("Jean, delete file notes.txt"),
            ("put", "notes.txt"),
        )
        self.assertEqual(
            JEAN_DESKTOP.trash_request("Hey Jean, please delete the folder old_drafts"),
            ("put", "old_drafts"),
        )
        self.assertEqual(
            JEAN_DESKTOP.trash_request("Jean, empty the trash"),
            ("clean", ""),
        )
        self.assertIsNone(
            JEAN_DESKTOP.trash_request("delete the unused function in app.py")
        )
        self.assertEqual(
            JEAN_DESKTOP.request_mode("smart", "Jean, delete file notes.txt"),
            "task",
        )
        self.assertEqual(
            JEAN_DESKTOP.request_mode("smart", "delete the unused function in app.py"),
            "task",
        )

        overlay = JEAN_DESKTOP.Overlay()
        try:
            with (
                mock.patch.object(overlay, "_handle_trash", wraps=overlay._handle_trash) as trash_spy,
                mock.patch.object(overlay.trash, "put", return_value="a" * 32) as put_mock,
                mock.patch.object(overlay, "_run_task") as run_task_mock,
            ):
                overlay._submit_request("smart", "Jean, delete file notes.txt")
                self.assertEqual(trash_spy.call_count, 1)
                run_task_mock.assert_not_called()

                overlay._submit_request("smart", "delete the unused function in app.py")
                run_task_mock.assert_called_once_with("delete the unused function in app.py")
        finally:
            overlay.close()

    def test_7_audio_selectors_capture_form_factors_unmeterable_output_and_capture_launcher(self):
        # Built-in (4), Bluetooth (3, 5, 6, 10), and USB (2, 4, 5, 10) inputs are accepted.
        for form, name in (
            (4, "Microphone Array (Realtek(R) Audio)"),
            (5, "Headset (WH-1000XM5 Hands-Free AG Audio)"),
            (6, "Handset (Bluetooth Hands-Free)"),
            (3, "Headphones (Bluetooth Audio Input)"),
            (2, "Line (Focusrite USB Audio)"),
            (10, "Microphone (USB PnP Audio Device)"),
        ):
            self.assertTrue(
                audio_meter.is_capture_input(19, form, name),
                f"Expected form={form} ({name}) to be accepted as a capture input",
            )

        # Output/digital form factors and loopback/mix virtual devices are rejected.
        for form, name in (
            (1, "Speakers (Realtek(R) Audio)"),
            (8, "SPDIF Interface"),
            (9, "HDMI Display Audio"),
            (10, "Stereo Mix (Realtek(R) Audio)"),
            (2, "What U Hear (Sound Blaster)"),
            (4, "Wave Out Mix"),
            (10, "CABLE Output Loopback"),
        ):
            self.assertFalse(
                audio_meter.is_capture_input(19, form, name),
                f"Expected form={form} ({name}) to be rejected",
            )

        # Verify AudioControls selector population with built-in, Bluetooth, and USB inputs.
        fake_meter = mock.MagicMock()
        capture_devices = [
            ("ep-builtin", "Microphone Array (Realtek(R) Audio)"),
            ("ep-bt", "Headset (Bluetooth Hands-Free)"),
            ("ep-usb", "Microphone (USB PnP Sound Device)"),
        ]
        render_devices = [
            ("ep-spk", "Speakers (Realtek(R) Audio)"),
            ("ep-hdmi", "HDMI (Display Audio)"),
        ]
        fake_meter.endpoints.side_effect = lambda cap: capture_devices if cap else render_devices
        fake_meter.default_endpoint.side_effect = lambda cap: "ep-usb" if cap else "ep-spk"
        fake_meter.volume_state.return_value = (75, False)

        from PyQt6.QtWidgets import QComboBox, QPushButton
        controls = desktop_panels.AudioControls(
            fake_meter,
            lambda cap: None,
            QPushButton("Wake"),
            QComboBox(),
            QComboBox(),
            lambda cap, ep: None,
        )
        controls.refresh()
        mic_combo = controls.selectors[True]
        self.assertEqual(
            [mic_combo.itemText(i) for i in range(mic_combo.count())],
            [name for _, name in capture_devices],
        )
        self.assertEqual(mic_combo.currentData(), "ep-usb")

        # Verify PlaybackMeter peak() handling when one output is unmeterable:
        # 1) Useful positive reading from another meterable output is preserved.
        # 2) When meterable outputs read 0.0 and an output is unmeterable, peak() returns None
        #    (never treating unknown playback as silence).
        meter = audio_meter.PlaybackMeter.__new__(audio_meter.PlaybackMeter)
        meter.refresh_at = float("inf")
        meter.meters = ["m1"]
        meter.complete = False  # One output failed Activate(IID_METER)

        with mock.patch.object(audio_meter, "method") as method_mock:
            def fake_read_positive(_m, out_ptr):
                ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_float))[0] = 0.42
                return 0

            method_mock.return_value = fake_read_positive
            self.assertAlmostEqual(meter.peak(), 0.42, places=5)

            def fake_read_zero(_m, out_ptr):
                ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_float))[0] = 0.0
                return 0

            method_mock.return_value = fake_read_zero
            self.assertIsNone(meter.peak())

            meter.complete = True
            self.assertEqual(meter.peak(), 0.0)

        # Verify PlaybackMeter.microphone() with built-in, Bluetooth, USB, loopback, and role mismatch.
        def check_mic_with_roles(role_specs, *, verify_all_roles):
            m = audio_meter.PlaybackMeter.__new__(audio_meter.PlaybackMeter)
            m.enumerator = 1
            m.ole = mock.MagicMock()

            def fake_method(interface, slot, result, *params):
                ptr = getattr(interface, "value", interface)
                if ptr == 1 and slot == 4:
                    def get_default(_enum, _flow, role, dev_ptr):
                        if role not in role_specs:
                            return -1
                        ctypes.cast(dev_ptr, ctypes.POINTER(audio_meter.POINTER))[0] = 100 + role
                        return 0
                    return get_default
                if ptr in (100, 101, 102) and slot == 4:
                    def open_store(dev, _mode, store_ptr):
                        dev_val = getattr(dev, "value", dev)
                        ctypes.cast(store_ptr, ctypes.POINTER(audio_meter.POINTER))[0] = dev_val + 100
                        return 0
                    return open_store
                if ptr in (200, 201, 202) and slot == 5:
                    role = ptr - 200
                    form_val, dev_name = role_specs[role]
                    buf = ctypes.create_unicode_buffer(dev_name)
                    open_buffers.append(buf)

                    def read_prop(_store, key_ptr, val_ptr):
                        key = ctypes.cast(key_ptr, ctypes.POINTER(audio_meter.PropertyKey))[0]
                        val = ctypes.cast(val_ptr, ctypes.POINTER(audio_meter.PropertyValue))[0]
                        if key.pid == audio_meter.FRIENDLY_NAME.pid:
                            val.vt = 31
                            val.value = ctypes.addressof(buf)
                        else:
                            val.vt = 19
                            val.value = form_val
                        ctypes.cast(val_ptr, ctypes.POINTER(audio_meter.PropertyValue))[0] = val
                        return 0
                    return read_prop
                return lambda *_a: 0

            open_buffers = []
            with (
                mock.patch.object(audio_meter, "method", side_effect=fake_method),
                mock.patch.object(audio_meter, "release", lambda _p: None),
            ):
                return m.microphone(verify_all_roles=verify_all_roles)

        for form_val, label in (
            (4, "Microphone Array (Built-in)"),
            (5, "Headset (Bluetooth Hands-Free)"),
            (2, "Line (USB Audio Interface)"),
            (10, "USB Condenser Microphone"),
        ):
            self.assertEqual(
                check_mic_with_roles({0: (form_val, label), 1: (form_val, label), 2: (form_val, label)}, verify_all_roles=True),
                label,
            )

        with self.assertRaisesRegex(OSError, "Set a microphone or headset mic"):
            check_mic_with_roles({1: (10, "Stereo Mix (Realtek)")}, verify_all_roles=False)

        with self.assertRaisesRegex(OSError, "Set a microphone or headset mic"):
            check_mic_with_roles({1: (1, "Speakers (Realtek)")}, verify_all_roles=False)

        with self.assertRaisesRegex(OSError, "Default Communication Device"):
            check_mic_with_roles(
                {
                    0: (4, "Microphone Array"),
                    1: (4, "Microphone Array"),
                    2: (5, "Headset (Bluetooth)"),
                },
                verify_all_roles=True,
            )

        # Check sounddevice using the exact Python launcher JEAN uses for voice_capture.py.
        for args_list in (voice_bench.UV_CAPTURE_ARGS, voice_bench.UV_ARGS_9, voice_bench.UV_ARGS_2):
            self.assertNotIn("--offline", args_list)
        argv, cwd = voice_bench.capture_command(
            HERE / "dummy.wav", HERE / "dummy.stop"
        )
        launcher_prefix = argv[: argv.index("python") + 1]
        proc = subprocess.run(
            [*launcher_prefix, "-c", "import sounddevice, numpy; print(sounddevice.__version__)"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), "0.5.6")

    def test_15_overlay_approvals_off_thread_calls_and_credential_isolation(self):
        overlay = JEAN_DESKTOP.Overlay()
        try:
            # 1) Browser and window-list operations route through _run_task (the desktop approval bridge).
            with mock.patch.object(overlay, "_run_task") as run_task_mock:
                overlay._browse("https://example.com/")
                run_task_mock.assert_called_once_with("/browse https://example.com/")
                run_task_mock.reset_mock()

                overlay._list_desktop_windows()
                run_task_mock.assert_called_once_with(
                    "/windows",
                    extra_env={"CUA_DRIVER_RS_TELEMETRY_ENABLED": "0"},
                )

            # 2) Test the overlay approval dialog and response bridging.
            sent_inputs = []
            overlay.task_proc = object()
            overlay.cancel_sent = False
            overlay.yolo.setChecked(False)
            with mock.patch.object(overlay, "_send_task_input", side_effect=sent_inputs.append):
                overlay._ask_approval({
                    "id": 7,
                    "summary": "Open https://example.com/ in controlled browser",
                    "operation": "drive_browser",
                    "tool": "browser",
                    "tier": "normal",
                    "capabilities": ["browser_automation"],
                    "timeout_ms": 30000,
                })
                self.assertIsNotNone(overlay.approval)
                self.assertIn("AWAITING APPROVAL", overlay.status.text())
                overlay._answer_approval("task approved", overlay.approval)
                self.app.processEvents()
                self.assertEqual(
                    sent_inputs,
                    [{"kind": "approve", "id": 7, "allow": True}],
                )

            # 3) Inspect child environment for app discovery using dummy keys and verify off-thread execution.
            overlay.model_profiles = {
                "main": {
                    **model_settings.DEFAULTS["main"],
                    "provider": "openai_compatible",
                    "api_key_env": "CUSTOM_MAIN_API_KEY",
                },
                "decision": {
                    **model_settings.DEFAULTS["decision"],
                    "mode": "shadow",
                    "api_key_env": "CUSTOM_DECISION_API_KEY",
                },
                "listening": model_settings.DEFAULTS["listening"].copy(),
            }
            main_thread = threading.current_thread()
            captured_calls = []
            done_event = threading.Event()

            def fake_jean(argv, timeout, cancel=None, env=None, use_saved_models=True):
                captured_calls.append({
                    "argv": argv,
                    "thread": threading.current_thread(),
                    "env": env,
                    "use_saved_models": use_saved_models,
                })
                done_event.set()
                return "Gmail.AppID\n", ""

            with (
                mock.patch.dict(os.environ, {
                    model_settings.MAIN_KEY: "sk-dummy-main-12345",
                    model_settings.DECISION_KEY: "sk-dummy-decision-12345",
                    "JEAN_MODEL_API_KEY": "sk-dummy-default-main",
                    "JEAN_DECISION_API_KEY": "sk-dummy-default-decision",
                    "CUSTOM_MAIN_API_KEY": "sk-dummy-custom-main",
                    "CUSTOM_DECISION_API_KEY": "sk-dummy-custom-decision",
                }),
                mock.patch.object(overlay, "_jean", side_effect=fake_jean),
                mock.patch.object(JEAN_DESKTOP.subprocess, "Popen") as popen_mock,
            ):
                overlay._open_gmail()
                self.assertTrue(done_event.wait(timeout=3))
                self.app.processEvents()
                self.assertEqual(len(captured_calls), 1)
                call = captured_calls[0]
                self.assertIsNot(call["thread"], main_thread)
                self.assertFalse(call["use_saved_models"])
                for forbidden in (
                    model_settings.MAIN_KEY,
                    model_settings.DECISION_KEY,
                    "JEAN_MODEL_API_KEY",
                    "JEAN_DECISION_API_KEY",
                    "CUSTOM_MAIN_API_KEY",
                    "CUSTOM_DECISION_API_KEY",
                ):
                    self.assertNotIn(forbidden, call["env"])
                    for value in call["env"].values():
                        self.assertNotIn("sk-dummy-", str(value))

                # Also check that _handle_memory runs off the Qt thread.
                captured_calls.clear()
                done_event.clear()
                self.assertTrue(overlay._handle_memory("list memories"))
                self.assertTrue(done_event.wait(timeout=3))
                self.assertIsNot(captured_calls[0]["thread"], main_thread)
                self.assertFalse(captured_calls[0]["use_saved_models"])
        finally:
            overlay.close()

    def test_16_workspace_trash_reliability(self):
        with tempfile.TemporaryDirectory(prefix="jean-trash-test-") as tmp:
            base = Path(tmp)
            ws = base / "workspace"
            ws.mkdir()

            # 1) Non-canonical data path (contains '..').
            non_canonical = base / "nested" / ".." / "trash-store"
            trash = workspace_trash.WorkspaceTrash(non_canonical)

            # 2) Simulated cross-drive move (EXDEV / winerror 17) during put and restore.
            disposable = ws / "subdir" / "deep" / "note.txt"
            disposable.parent.mkdir(parents=True)
            disposable.write_text("recoverable data", encoding="utf-8")

            def exdev_rename(self_path, target):
                err = OSError(errno.EXDEV, "Cross-device link")
                err.winerror = 17
                raise err

            with mock.patch.object(Path, "rename", exdev_rename):
                entry_id = trash.put(ws, "subdir/deep/note.txt")
            self.assertFalse(disposable.exists())
            self.assertEqual(len(trash.list()), 1)

            # 3) Missing restore parents: remove subdir/deep and subdir before restoring.
            (ws / "subdir" / "deep").rmdir()
            (ws / "subdir").rmdir()

            with mock.patch.object(Path, "rename", exdev_rename):
                restored = trash.restore(entry_id)
            self.assertEqual(restored, disposable.resolve())
            self.assertEqual(disposable.read_text(encoding="utf-8"), "recoverable data")

            # 4) Failed cross-drive copy during put preserves original workspace file and leaves no trash entry.
            fail_file = ws / "keep_me.txt"
            fail_file.write_text("must survive failed copy", encoding="utf-8")
            with (
                mock.patch.object(Path, "rename", exdev_rename),
                mock.patch.object(workspace_trash.shutil, "copy2", side_effect=OSError("disk full")),
            ):
                with self.assertRaises(OSError):
                    trash.put(ws, "keep_me.txt")
            self.assertTrue(fail_file.exists())
            self.assertEqual(fail_file.read_text(encoding="utf-8"), "must survive failed copy")
            self.assertEqual(trash.list(), [])

            # 5) Occupied restore path & failed copy during restore both preserve the trash entry.
            entry_id = trash.put(ws, "keep_me.txt")
            fail_file.write_text("new occupant", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                trash.restore(entry_id)
            self.assertEqual(fail_file.read_text(encoding="utf-8"), "new occupant")
            self.assertEqual(len(trash.list()), 1)

            fail_file.unlink()
            with (
                mock.patch.object(Path, "rename", exdev_rename),
                mock.patch.object(workspace_trash.shutil, "copy2", side_effect=OSError("copy interrupted")),
            ):
                with self.assertRaises(OSError):
                    trash.restore(entry_id)
            self.assertFalse(fail_file.exists())
            self.assertEqual(len(trash.list()), 1)
            # Now restore succeeds cleanly.
            trash.restore(entry_id)
            self.assertEqual(fail_file.read_text(encoding="utf-8"), "must survive failed copy")

            # 6) Read-only file and read-only folder purge.
            ro_dir = ws / "ro_folder"
            ro_dir.mkdir()
            ro_child = ro_dir / "pack.idx"
            ro_child.write_text("readonly pack", encoding="utf-8")
            os.chmod(ro_child, stat.S_IREAD)
            trash.put(ws, "ro_folder")
            os.chmod(fail_file, stat.S_IREAD)
            trash.put(ws, "keep_me.txt")
            self.assertEqual(trash.purge(everything=True), 2)
            self.assertEqual(trash.list(), [])

    def test_17_unmeterable_secondary_output_does_not_deadlock_wake(self):
        meter = audio_meter.PlaybackMeter.__new__(audio_meter.PlaybackMeter)
        meter.refresh_at = float("inf")
        meter.meters = ["m1"]
        meter.default_meter = "m_default"
        meter.complete = False  # An unrelated secondary output was unmeterable.

        with mock.patch.object(audio_meter, "method") as method_mock:
            def fake_zero(_m, out_ptr):
                ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_float))[0] = 0.0
                return 0

            method_mock.return_value = fake_zero
            # Conservative peak() still reports None for unknown secondary device...
            self.assertIsNone(meter.peak())
            # ...while wake_playback_peak() checks the default speaker and sees silence (0.0).
            self.assertEqual(meter.wake_playback_peak(), 0.0)

            def fake_playing(_m, out_ptr):
                ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_float))[0] = 0.25
                return 0

            method_mock.return_value = fake_playing
            self.assertAlmostEqual(meter.wake_playback_peak(), 0.25, places=5)

            meter.default_meter = None
            method_mock.return_value = fake_zero
            self.assertIsNone(meter.wake_playback_peak())

    def test_18_nonblocking_clock_chat_context_and_smart_task_escalation(self):
        # Sri Lanka clock computes in pure Python without spawning PowerShell.
        with mock.patch.object(JEAN_DESKTOP.subprocess, "run") as run_mock:
            answer = JEAN_DESKTOP.clock_answer("sri-lanka")
            self.assertIn("in Sri Lanka.", answer)
            run_mock.assert_not_called()

        with mock.patch.object(JEAN_DESKTOP.Overlay, "refresh"):
            overlay = JEAN_DESKTOP.Overlay()
        try:
            # Rolling chat context passed on second turn and cleared by "new conversation".
            calls = []
            done = threading.Event()

            def fake_chat_jean(argv, timeout, cancel=None, env=None, use_saved_models=True):
                calls.append(list(argv))
                done.set()
                return "Hello Rashen, standing by.", ""

            with (
                mock.patch.object(overlay, "_jean", side_effect=fake_chat_jean),
                mock.patch.object(overlay, "_speak_async"),
            ):
                overlay.busy = True
                overlay._run_chat("Hi JEAN")
                self.assertTrue(done.wait(timeout=3))
                self.app.processEvents()
                self.assertEqual(len(overlay.chat_history), 2)

                done.clear()
                overlay.busy = True
                overlay._run_chat("What did I just say?")
                self.assertTrue(done.wait(timeout=3))
                self.app.processEvents()
                self.assertIn("--context", calls[1])
                ctx_val = calls[1][calls[1].index("--context") + 1]
                self.assertIn("User: Hi JEAN", ctx_val)

                overlay.busy = True
                overlay._submit_request("chat", "new conversation")
                self.assertEqual(overlay.chat_history, [])

            # Smart-mode auto-escalation when chat reply indicates "run as a task".
            escalated = []
            esc_done = threading.Event()

            def fake_escalate_jean(argv, timeout, cancel=None, env=None, use_saved_models=True):
                return "I can help with that — please run as a task.", ""

            def on_escalate(task_text):
                escalated.append(task_text)
                esc_done.set()

            with (
                mock.patch.object(overlay, "_jean", side_effect=fake_escalate_jean),
                mock.patch.object(overlay, "_run_task", side_effect=on_escalate),
                mock.patch.object(overlay, "_speak_async"),
            ):
                overlay.busy = True
                overlay._run_chat("check my memory pressure")
                deadline = JEAN_DESKTOP.time.monotonic() + 3.0
                while not esc_done.is_set() and JEAN_DESKTOP.time.monotonic() < deadline:
                    self.app.processEvents()
                    JEAN_DESKTOP.time.sleep(0.01)
                self.assertEqual(escalated, ["check my memory pressure"])

            # Wake and polite prefixes are stripped for task delegation commands.
            with mock.patch.object(overlay, "_run_task") as run_task_mock:
                overlay._submit_request("task", "Jean, please start with Codex. Fix the test")
                run_task_mock.assert_called_once_with("start with Codex. Fix the test")
        finally:
            overlay.close()

    def test_voice_picker_previews_without_selecting_and_restores_per_engine(self):
        from PyQt6.QtCore import QPoint, QSettings, Qt
        from PyQt6.QtTest import QTest
        from voice_picker import Voice

        voices = [Voice("edge", "en-US-AvaMultilingualNeural", "Ava", "US"),
                  Voice("kokoro", "af_bella", "Bella", "US"),
                  Voice("kokoro", "bf_emma", "Emma", "GB"),
                  Voice("sapi", "", "System default")]
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(str(Path(tmp) / "desktop.ini"), QSettings.Format.IniFormat)
            settings.setValue("voice", "Microsoft Zira Desktop")
            settings.setValue("wake_enabled", False)
            with (
                mock.patch.object(JEAN_DESKTOP, "QSettings", return_value=settings),
                mock.patch.object(JEAN_DESKTOP, "available_voices", return_value=voices),
                mock.patch.object(JEAN_DESKTOP.Overlay, "refresh"),
                mock.patch.object(JEAN_DESKTOP.Overlay, "_jean", return_value=("", "")),
            ):
                overlay = JEAN_DESKTOP.Overlay()
                try:
                    overlay.show_settings()
                    dialog = overlay.settings_dialog
                    dialog.tabs.setCurrentIndex(1)
                    box = dialog.voice_box
                    self.assertEqual(box.currentData(), voices[0].key)
                    box.showPopup()
                    self.app.processEvents()
                    view = box.view()
                    pos = view.visualRect(box.model().index(2, 0)).center()
                    with mock.patch.object(overlay, "_start_speech_chunk") as start:
                        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(18, pos.y()))
                        start.assert_called_once_with(voices[2].greeting, False, preview=voices[2])
                        self.assertTrue(view.isVisible())
                        self.assertEqual(overlay.voice_choice.currentIndex(), 0)
                        self.assertEqual(settings.value("voice"), "Microsoft Zira Desktop")
                    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=pos)
                    self.assertEqual(overlay.voice_choice.currentData(), "bf_emma")
                    self.assertEqual(dialog.tts_provider_box.currentData(), "kokoro")
                    overlay.set_tts_provider("edge")
                    overlay.set_tts_provider("kokoro")
                    self.assertEqual(box.currentData(), "bf_emma")
                    overlay._mark_preview(voices[2])
                    overlay.preview_sample(2)
                    self.assertIsNone(box.preview_key)
                finally:
                    overlay.close()
                again = JEAN_DESKTOP.Overlay()
                try:
                    self.assertEqual(again.voice_choice.currentData(), "bf_emma")
                finally:
                    again.close()

    def test_smart_wake_yolo_startup_is_optional_and_allows_session_changes(self):
        from PyQt6.QtCore import QSettings
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(str(Path(tmp) / "desktop.ini"), QSettings.Format.IniFormat)
            settings.setValue("startup/smart_wake_yolo", True)
            settings.setValue("mode", "task")
            settings.setValue("wake_enabled", False)
            settings.setValue("yolo", False)
            with (
                mock.patch.object(JEAN_DESKTOP, "QSettings", return_value=settings),
                mock.patch.object(JEAN_DESKTOP.Overlay, "_sync_wake_listener"),
                mock.patch.object(JEAN_DESKTOP.Overlay, "_jean", return_value=("", "")),
            ):
                for _ in range(2):
                    ov = JEAN_DESKTOP.Overlay()
                    try:
                        self.assertEqual((ov.experience, ov.mode), ("pro", "smart"))
                        self.assertTrue(ov.wake_button.isChecked())
                        self.assertTrue(ov.yolo.isChecked())
                        ov.wake_button.setChecked(False)
                        ov.yolo.setChecked(False)
                        ov.set_mode("chat")
                        self.assertFalse(ov.wake_button.isChecked())
                        self.assertFalse(ov.yolo.isChecked())
                        self.assertEqual(ov.mode, "chat")
                    finally:
                        ov.close()
                settings.setValue("startup/smart_wake_yolo", False)
                ov = JEAN_DESKTOP.Overlay()
                try:
                    self.assertFalse(ov.wake_button.isChecked())
                    self.assertFalse(ov.yolo.isChecked())
                finally:
                    ov.close()

    def test_personal_recall_and_pro_startup(self):
        from PyQt6.QtCore import QSettings
        self.assertEqual(JEAN_DESKTOP.clock_request("Jin, what is the time right now?"), "device")
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(str(Path(tmp) / "desktop.ini"), QSettings.Format.IniFormat)
            settings.setValue("experience", "pro")
            with mock.patch.object(JEAN_DESKTOP, "QSettings", return_value=settings), mock.patch.object(JEAN_DESKTOP.Overlay, "refresh"):
                for mode, yolo in (("smart", True), ("chat", False), ("task", True)):
                    overlay = JEAN_DESKTOP.Overlay()
                    try:
                        self.assertEqual(overlay.mode, mode)
                        self.assertEqual(overlay.yolo.isChecked(), yolo)
                        self.assertEqual(overlay.mode_btn.text(), "Mode: " + mode.capitalize())
                        for phrase in ("Do you know about my GitHub profile", "Jean, do you remember my Git Hub profile?"):
                            done = threading.Event()
                            def reply(*args, **kwargs):
                                done.set()
                                return "No matching memories.", ""
                            with mock.patch.object(overlay, "_jean", side_effect=reply) as cli, mock.patch.object(overlay, "_run_task") as task, mock.patch.object(overlay, "_run_chat") as chat:
                                overlay._submit_request(mode, phrase)
                                self.assertTrue(done.wait(3))
                                self.assertEqual(cli.call_args.args[0][1:], ["memory", "recall", "--spoken", "--personal", "--", "GitHub"])
                                task.assert_not_called()
                                chat.assert_not_called()
                                self.app.processEvents()
                        overlay.set_mode("task" if mode == "chat" else "chat")
                        overlay.yolo.setChecked(not yolo)
                    finally:
                        overlay.close()

    def test_19_jarvis_voice_flow_spoken_memory_dreaming_and_playbooks(self):
        with mock.patch.object(JEAN_DESKTOP.Overlay, "refresh"):
            overlay = JEAN_DESKTOP.Overlay()
        try:
            # 1) Spoken replies read real memory content cleanly without raw IDs.
            overlay.voice_reply = ["fallback"]
            overlay.show_result("Local memory", "f-abc123\tscope=global\tcreated=1 updated=1\tOperator prefers Rust")
            self.assertEqual(overlay.voice_reply[0], "Operator prefers Rust")

            overlay.voice_reply = ["fallback"]
            overlay.show_result("Dream cycle complete", "Dream cycle (deterministic): scanned 4 episodes; created 2 notes.")
            self.assertIn("scanned 4 episodes", overlay.voice_reply[0])
            overlay.voice_reply = None

            # 2) Memory recall, self-update, offline dream, deep dream, and playbooks routing.
            calls = []
            done = threading.Event()

            def fake_jean(argv, timeout, cancel=None, env=None, use_saved_models=True):
                calls.append((list(argv), use_saved_models))
                done.set()
                return "Dream cycle complete.", ""

            with (
                mock.patch.object(overlay, "_jean", side_effect=fake_jean),
                mock.patch.object(overlay, "_speak_async"),
            ):
                for phrase, expected_sub, expected_models in (
                    ("Jean, what do you remember about Rust?", "recall", False),
                    ("Update memory: Actually, my editor is Cursor", "observe", False),
                    ("Jean, dream now", "dream", False),
                    ("deep dream", "dream", True),
                ):
                    calls.clear()
                    done.clear()
                    self.assertTrue(overlay._handle_memory(phrase), f"unhandled: {phrase}")
                    self.assertTrue(done.wait(timeout=3))
                    self.app.processEvents()
                    self.assertIn(expected_sub, calls[0][0])
                    self.assertEqual(calls[0][1], expected_models)

                # Wait for background work_finished signal to settle before idle dream check.
                self.app.processEvents()
                # Idle dreaming triggers off-thread after 3+ turns when idle.
                calls.clear()
                done.clear()
                overlay.busy = False
                overlay.dream_running = False
                overlay.pending_dream_turns = 3
                overlay._maybe_idle_dream()
                self.assertTrue(done.wait(timeout=3))
                deadline = JEAN_DESKTOP.time.monotonic() + 1.0
                while overlay.pending_dream_turns != 0 and JEAN_DESKTOP.time.monotonic() < deadline:
                    self.app.processEvents()
                    JEAN_DESKTOP.time.sleep(0.01)
                self.assertIn("dream", calls[0][0])
                self.assertEqual(overlay.pending_dream_turns, 0)

            with mock.patch.object(overlay, "_run_task") as run_task_mock:
                self.assertTrue(overlay._handle_workflow("Jean, list playbooks"))
                run_task_mock.assert_called_once_with("/playbook list")
                run_task_mock.reset_mock()
                self.assertTrue(overlay._handle_workflow("run playbook morning-check"))
                run_task_mock.assert_called_once_with("/playbook run morning-check")

            # 3) JARVIS conversational voice turn: empty miss retries once; standby phrase ends cleanly.
            with (
                mock.patch.object(overlay, "_speak_async") as speak_mock,
            ):
                t1 = JEAN_DESKTOP.VoiceTurn("smart", "project9-whisper", None, tempfile.TemporaryDirectory(), conversational=True)
                overlay.voice_turn = t1
                overlay.voice_session = True
                overlay._on_decoded(t1, "", "", 100)
                self.assertTrue(overlay.voice_session, "first empty miss should keep conversation open for one retry")
                self.assertEqual(overlay.voice_misses, 1)

                t2 = JEAN_DESKTOP.VoiceTurn("smart", "project9-whisper", None, tempfile.TemporaryDirectory(), conversational=True)
                overlay.voice_turn = t2
                overlay._on_decoded(t2, "Thank you Jean", "", 100)
                self.assertFalse(overlay.voice_session, "thank you should gracefully enter standby")
                self.assertIn("Standing by", speak_mock.call_args[0][0])
        finally:
            overlay.close()

    def test_20_overlay_repaint_safety_and_non_clipping_resizes(self):
        from PyQt6.QtCore import Qt

        overlay = JEAN_DESKTOP.Overlay()
        try:
            # No QGraphicsDropShadowEffect offscreen proxy on the translucent window card.
            self.assertIsNone(overlay.card.graphicsEffect())
            self.assertTrue(bool(overlay.windowFlags() & Qt.WindowType.NoDropShadowWindowHint))
            self.assertTrue(bool(overlay.detail.alignment() & Qt.AlignmentFlag.AlignTop))

            overlay.toggle_message()
            overlay.show()
            self.app.processEvents()
            initial_card_w = overlay.card.width()

            # Simulate listening -> speaking with multi-line replies that previously clipped text
            # and pushed the card upward into the Reactor animation area.
            overlay.talk.setText("■ End recording")
            overlay.show_result(
                "Microphone is listening",
                "Speak now or say “Stop JEAN” to end the conversation.",
            )
            self.app.processEvents()
            self.assertEqual(overlay.card.width(), initial_card_w)

            overlay.talk.setText("● Talk")
            overlay.status.setText("●  SPEAKING")
            for text in (
                "JEAN. Glad to hear you're happy, sir. I'll keep the systems running smoothly — just give me the word when you need something done.",
                "Line one verifies a longer five-line spoken reply while JEAN speaks aloud on Windows. "
                "Line two checks that the card expands smoothly downward without shifting the ring or overlapping the reactor. "
                "Line three ensures crisp text.",
            ):
                overlay.show_result("JEAN", text)
                self.app.processEvents()
                reactor_bottom = overlay.reactor.y() + overlay.reactor.height()
                self.assertGreaterEqual(
                    overlay.card.y(),
                    reactor_bottom + 4,
                    "card must stay cleanly separated below the animating Reactor",
                )
                needed_detail_h = min(
                    overlay.detail.heightForWidth(overlay.detail.width()),
                    overlay.detail.maximumHeight(),
                )
                self.assertGreaterEqual(
                    overlay.detail.height(),
                    needed_detail_h,
                    "multi-line detail text must not be vertically clipped",
                )
                self.assertGreaterEqual(
                    overlay.entry.height(),
                    38,
                    "input QLineEdit must not be vertically squished",
                )
                self.assertEqual(
                    overlay.card.width(),
                    initial_card_w,
                    "long wrapped replies must not jitter the card width",
                )

            # Opening and closing a section preserves reactor gap and clean sizing.
            overlay._toggle_section("activity", True)
            self.app.processEvents()
            self.assertGreaterEqual(
                overlay.card.y(),
                overlay.reactor.y() + overlay.reactor.height() + 4,
            )
            overlay._toggle_section("activity", False)
            self.app.processEvents()
            self.assertGreaterEqual(
                overlay.detail.height(),
                min(overlay.detail.heightForWidth(overlay.detail.width()), overlay.detail.maximumHeight()),
            )
        finally:
            overlay.close()

    def test_21_browser_origin_approval_and_youtube_bing_routing(self):
        overlay = JEAN_DESKTOP.Overlay()
        try:
            # 1) Unlisted browser origin approval is NEVER auto-approved by YOLO mode.
            sent_inputs = []
            overlay.task_proc = object()
            overlay.cancel_sent = False
            overlay.yolo.setChecked(True)
            with mock.patch.object(overlay, "_send_task_input", side_effect=sent_inputs.append):
                overlay._ask_approval({
                    "id": 21,
                    "summary": "allow unlisted browser origin https://www.youtube.com (outside [browser] allowed_origins; redirects to other origins remain blocked)",
                    "operation": "browser_origin_access",
                    "tool": "browser.local",
                    "tier": "normal",
                    "capabilities": ["network_egress_new_domain", "browser.drive"],
                    "timeout_ms": 30000,
                })
                self.assertEqual(sent_inputs, [], "YOLO must not auto-approve browser_origin_access")
                self.assertIsNotNone(overlay.approval)
                self.assertIn("https://www.youtube.com", overlay.approval.text())
                self.assertIn("AWAITING APPROVAL", overlay.status.text())
                overlay._answer_approval("task approved", overlay.approval)
                self.app.processEvents()
                self.assertEqual(sent_inputs, [{"kind": "approve", "id": 21, "allow": True}])
            overlay.task_proc = None

            # 2) YouTube playback and Bing search route through _run_task (controlled browser + approval + verification).
            with (
                mock.patch.object(overlay, "_run_task") as run_task_mock,
                mock.patch.object(JEAN_DESKTOP.QDesktopServices, "openUrl") as open_url_mock,
            ):
                for phrase in (
                    "Play Me at the zoo on YouTube",
                    "Open YouTube and play lofi beats",
                    "Play https://www.youtube.com/watch?v=jNQXAC9IVRw",
                    "Search rust programming on Bing",
                    "Open Bing",
                ):
                    run_task_mock.reset_mock()
                    open_url_mock.reset_mock()
                    overlay._submit_request("task", phrase)
                    run_task_mock.assert_called_once_with(phrase)
                    open_url_mock.assert_not_called()

                run_task_mock.reset_mock()
                overlay._browse("--verify-video https://www.youtube.com/watch?v=jNQXAC9IVRw")
                run_task_mock.assert_called_once_with(
                    "/browse --verify-video https://www.youtube.com/watch?v=jNQXAC9IVRw"
                )
        finally:
            overlay.close()

    def test_22_gui_efficiency_settings_persistence_and_yolo_guard(self):
        from PyQt6.QtCore import QSettings

        with tempfile.TemporaryDirectory(prefix="jean-gui-settings-") as tmp:
            ini_path = Path(tmp) / "desktop.ini"
            def make_settings(*_args, **_kwargs):
                return QSettings(str(ini_path), QSettings.Format.IniFormat)

            with mock.patch.object(JEAN_DESKTOP, "QSettings", side_effect=make_settings):
                overlay = JEAN_DESKTOP.Overlay()
                try:
                    # 1) Efficiency: when OS RegisterHotKey succeeds, the 50 Hz fallback polling timer stays stopped.
                    if overlay.hotkey_registered:
                        self.assertFalse(
                            overlay.hotkey_timer.isActive(),
                            "hotkey polling timer should stay off when RegisterHotKey succeeded",
                        )

                    # 2) Efficiency & Wake On/Off: when Wake is Off and not speaking, tick() does not poll COM playback meter.
                    # Even when playback is active (0.45) and Wake is On, tick() does not poll or pause Wake.
                    fake_meter = mock.MagicMock()
                    fake_meter.wake_playback_peak.return_value = 0.45
                    fake_meter.microphone.return_value = "Microphone Array"
                    overlay.playback_meter = fake_meter
                    overlay.speaking_proc = None
                    overlay.wake_button.setChecked(False)
                    self.assertEqual(overlay.wake_button.text(), "Wake: Off")
                    overlay.tick()
                    fake_meter.wake_playback_peak.assert_not_called()
                    fake_meter.peak.assert_not_called()

                    with mock.patch.object(overlay, "_sync_wake_listener"):
                        overlay.wake_button.setChecked(True)
                    self.assertEqual(overlay.wake_button.text(), "Wake: On")
                    overlay.tick()
                    fake_meter.wake_playback_peak.assert_not_called()
                    self.assertEqual(overlay.wake_button.text(), "Wake: On")
                    self.assertTrue(overlay._wake_idle())
                    self.assertTrue(overlay._can_listen_for_stop())
                    with mock.patch.object(overlay, "_sync_wake_listener"):
                        overlay.wake_button.setChecked(False)
                    self.assertEqual(overlay.wake_button.text(), "Wake: Off")

                    # 3) Safety: toggling YOLO on while a browser_origin_access dialog is open must NOT auto-approve it.
                    sent_inputs = []
                    overlay.task_proc = object()
                    overlay.cancel_sent = False
                    overlay.yolo.setChecked(False)
                    with mock.patch.object(overlay, "_send_task_input", side_effect=sent_inputs.append):
                        overlay._ask_approval({
                            "id": 99,
                            "summary": "allow unlisted browser origin https://www.bing.com",
                            "operation": "browser_origin_access",
                            "tool": "browser.local",
                            "tier": "normal",
                            "capabilities": ["network_egress_new_domain", "browser.drive"],
                            "timeout_ms": 30000,
                        })
                        overlay.yolo.setChecked(True)
                        self.app.processEvents()
                        self.assertEqual(
                            sent_inputs,
                            [],
                            "_set_yolo must never auto-approve an open browser_origin_access dialog",
                        )
                        if overlay.approval is not None:
                            overlay.approval.reject()
                            self.app.processEvents()
                    overlay.task_proc = None

                    # 4) Unified SettingsDialog: clean 4 tabs, always-Smart mode, wake sync, respects quiet mode & idle dream toggle.
                    self.assertEqual(overlay.mode, "smart")
                    self.assertTrue(overlay.mode_btn.isHidden())
                    overlay.show_settings()
                    self.app.processEvents()
                    dlg = overlay.settings_dialog
                    self.assertIsNotNone(dlg)
                    self.assertFalse(hasattr(dlg, "mode_box"))
                    self.assertEqual(dlg.tabs.count(), 4)
                    self.assertEqual(
                        [dlg.tabs.tabText(i).replace("&&", "&") for i in range(4)],
                        ["General", "Voice & Audio", "Safety & Tools", "Memory & Playbooks"],
                    )
                    with mock.patch.object(overlay, "_sync_wake_listener"):
                        overlay.wake_button.setChecked(True)
                    self.assertTrue(dlg.wake_check.isChecked())
                    with mock.patch.object(overlay, "_sync_wake_listener"):
                        overlay.wake_button.setChecked(False)
                    self.assertFalse(dlg.wake_check.isChecked())

                    overlay.set_speak_replies(False)
                    overlay.set_brief_speech(False)
                    overlay.set_idle_dream_enabled(False)
                    overlay.set_workspace_path(tmp)

                    # Dead capture_standby process is discarded rather than reused by _start_capture.
                    dead_standby = mock.MagicMock()
                    dead_standby.poll.return_value = 2
                    dead_standby.stdin = mock.MagicMock()
                    dead_standby.stdout = mock.MagicMock()
                    overlay.capture_standby = dead_standby
                    fresh_proc = mock.MagicMock()
                    fresh_proc.stdout = iter([])
                    fresh_proc.poll.return_value = 0
                    with (
                        mock.patch.object(JEAN_DESKTOP.subprocess, "Popen", return_value=fresh_proc) as popen_cap,
                        mock.patch.object(JEAN_DESKTOP.threading, "Thread") as thread_mock,
                    ):
                        overlay._start_capture()
                    self.assertTrue(popen_cap.called)
                    dead_standby.stdin.write.assert_not_called()
                    capture_threads = [
                        c for c in thread_mock.call_args_list
                        if c.kwargs.get("target") == overlay._capture_reader
                    ]
                    self.assertEqual(len(capture_threads), 1)
                    if overlay.voice_turn is not None:
                        overlay._finish_voice(overlay.voice_turn)
                        overlay.listening = False
                        overlay.capture_proc = None

                    # Quiet mode suppresses spoken output unless force=True (speaker test).
                    with mock.patch.object(JEAN_DESKTOP.subprocess, "Popen") as popen_mock:
                        overlay._speak_async("Hello silent mode", False)
                        popen_mock.assert_not_called()

                    # Idle dream disabled suppresses idle dreaming even with 3+ pending turns.
                    with mock.patch.object(overlay, "_jean") as jean_mock:
                        overlay.pending_dream_turns = 5
                        overlay._maybe_idle_dream()
                        jean_mock.assert_not_called()

                    dlg.close()
                finally:
                    overlay.close()

                # Simple mode stays Smart even if Pro previously used another mode.
                make_settings().setValue("mode", "chat")
                overlay2 = JEAN_DESKTOP.Overlay()
                try:
                    self.assertEqual(overlay2.mode, "smart")
                    self.assertFalse(overlay2.speak_replies)
                    self.assertFalse(overlay2.brief_speech)
                    self.assertFalse(overlay2.idle_dream_enabled)
                    self.assertFalse(overlay2.wake_button.isChecked())
                    self.assertEqual(overlay2.workspace.text(), tmp)
                finally:
                    overlay2.close()

    def test_23_acoustic_barge_in_echo_guard_and_capture_reopen(self):
        self.assertEqual(barge_in.parse_barge_in_line("HEARD 0.91 Stop Jean"), (0.91, "Stop Jean"))
        self.assertIsNone(barge_in.parse_barge_in_line("READY"))

        gate = barge_in.BargeInGate
        # Reject attack transient, low confidence, speaker echo, and self-mention when TTS says JEAN.
        self.assertFalse(gate.should_trigger("Jean", 0.95, speaker_peak=0.2, mic_peak=0.4, elapsed_ms=100)[0])
        self.assertFalse(gate.should_trigger("Jean", 0.72, speaker_peak=0.0, mic_peak=0.3, elapsed_ms=500)[0])
        self.assertFalse(gate.should_trigger("Jean", 0.90, speaker_peak=0.30, mic_peak=0.14, elapsed_ms=600)[0])
        self.assertFalse(gate.should_trigger(
            "Jean", 0.85, spoken_text="This is JEAN reporting status.",
            speaker_peak=0.25, mic_peak=0.32, elapsed_ms=600,
        )[0])
        self.assertFalse(gate.should_trigger("Jean", 0.90, speaker_peak=0.25, mic_peak=None, elapsed_ms=600)[0])

        # Accept real near-field user speech above speaker floor.
        ok, _ = gate.should_trigger(
            "Stop Jean", 0.93, spoken_text="Here is the status.",
            speaker_peak=0.20, mic_peak=0.36, elapsed_ms=700,
        )
        self.assertTrue(ok)

        # Verify Overlay barge-in rejects echo and triggers capture on near-field speech, flushing speech queue.
        overlay = JEAN_DESKTOP.Overlay()
        try:
            fake_proc = mock.MagicMock()
            fake_proc.poll.return_value = None
            fake_meter = mock.MagicMock()
            overlay.playback_meter = fake_meter
            overlay.speaking_proc = fake_proc
            overlay.speech_queue.append(("Second sentence.", False, False))
            overlay.current_spoken_text = "JEAN status update."
            overlay.speech_started_at = JEAN_DESKTOP.time.monotonic() - 1.0
            overlay.barge_in_enabled = True

            # Echo case: must NOT stop playback.
            fake_meter.wake_playback_peak.return_value = 0.25
            fake_meter.capture_peak.return_value = 0.10
            with mock.patch.object(overlay, "_open_mic_after_barge_in") as reopen_mock:
                overlay._on_barge_in_heard(0.89, "Jean")
                self.assertIs(overlay.speaking_proc, fake_proc)
                self.assertEqual(len(overlay.speech_queue), 1)
                reopen_mock.assert_not_called()

            # Real near-field barge-in: must stop speech, clear queue, and schedule mic reopen.
            fake_meter.wake_playback_peak.return_value = 0.18
            fake_meter.capture_peak.return_value = 0.42
            with mock.patch.object(JEAN_DESKTOP.QTimer, "singleShot") as timer_mock:
                overlay._on_barge_in_heard(0.94, "Stop Jean")
                self.assertIsNone(overlay.speaking_proc)
                self.assertEqual(len(overlay.speech_queue), 0)
                self.assertTrue(
                    any(c.args and c.args[0] == 180 for c in timer_mock.call_args_list),
                    f"expected 180ms capture reopen timer, got {timer_mock.call_args_list}",
                )
        finally:
            overlay.close()

    def test_24_streaming_chat_ndjson_and_sentence_tts_queue(self):
        ready, rem = JEAN_DESKTOP.split_speakable_sentences("First sentence done. Second part still")
        self.assertEqual(ready, ["First sentence done."])
        self.assertEqual(rem, "Second part still")

        overlay = JEAN_DESKTOP.Overlay()
        try:
            # Verify sentence queue sequencing and flush on stop_speech_playback().
            started_texts = []

            def fake_chunk(text, task_result, *, full=False):
                started_texts.append(text)
                proc = mock.MagicMock()
                proc.poll.return_value = None
                overlay.speaking_proc = proc

            with mock.patch.object(overlay, "_start_speech_chunk", side_effect=fake_chunk):
                overlay.speak_replies = True
                overlay._enqueue_speech("Sentence one.", False)
                overlay._enqueue_speech("Sentence two.", False)
                overlay._enqueue_speech("Sentence three.", False)
                self.assertEqual(started_texts, ["Sentence one."])
                self.assertEqual(len(overlay.speech_queue), 2)

                # Natural completion pops sentence two.
                p1 = overlay.speaking_proc
                overlay._on_playback_finished(p1, "")
                self.assertEqual(started_texts, ["Sentence one.", "Sentence two."])

                # Stop speech clears queued sentence three.
                overlay.stop_speech_playback()
                self.assertEqual(len(overlay.speech_queue), 0)
                self.assertIsNone(overlay.speaking_proc)

            # Verify _run_chat consumes --stream NDJSON deltas, updates chat_history, and speaks incrementally.
            spoken_calls = []
            done = threading.Event()

            def fake_jean_stream(argv, timeout, on_line, cancel=None, env=None, use_saved_models=True):
                self.assertIn("--stream", argv)
                for frame in (
                    {"delta": "Systems are nominal and ready. "},
                    {"delta": "Standing by for your next command."},
                    {"done": True, "text": "Systems are nominal and ready. Standing by for your next command."},
                ):
                    on_line(json.dumps(frame) + "\n")
                done.set()
                return "", ""

            with (
                mock.patch.object(overlay, "_jean_stream", side_effect=fake_jean_stream),
                mock.patch.object(
                    overlay, "_enqueue_speech",
                    side_effect=lambda txt, tr, **kw: spoken_calls.append(txt),
                ),
            ):
                overlay.speak_replies = True
                overlay.busy = True
                overlay._run_chat("Status check")
                self.assertTrue(done.wait(timeout=3))
                deadline = JEAN_DESKTOP.time.monotonic() + 2.0
                while overlay.busy and JEAN_DESKTOP.time.monotonic() < deadline:
                    self.app.processEvents()
                    JEAN_DESKTOP.time.sleep(0.01)
                self.app.processEvents()
                self.assertEqual(len(spoken_calls), 2)
                self.assertEqual(len(overlay.chat_history), 2)
                self.assertIn("Systems are nominal", overlay.detail.text())
        finally:
            overlay.close()

    def test_25_real_cli_reminders_lifecycle_and_overlay_alerts(self):
        # Verify natural reminder/timer phrase parsing.
        self.assertEqual(
            JEAN_DESKTOP.parse_reminder_request("Jean, please set a timer for 5 minutes called Tea"),
            ["add", "Tea", "--in", "5 minutes", "--kind", "timer"],
        )
        self.assertEqual(
            JEAN_DESKTOP.parse_reminder_request("Remind me in 20m to check the build"),
            ["add", "check the build", "--in", "20m", "--kind", "reminder"],
        )
        self.assertEqual(
            JEAN_DESKTOP.parse_reminder_request("Remind me every 1h to drink water"),
            ["add", "drink water", "--every", "1h", "--kind", "recurring"],
        )
        self.assertEqual(JEAN_DESKTOP.parse_reminder_request("list reminders"), ["list"])
        self.assertEqual(JEAN_DESKTOP.parse_reminder_request("cancel reminder Tea"), ["cancel", "--", "Tea"])

        # Real CLI SQLite roundtrip against isolated temp JEAN_DATA_DIR.
        if JEAN_DESKTOP.EXE.is_file():
            with tempfile.TemporaryDirectory(prefix="jean-remind-e2e-") as tmp:
                env = {**os.environ, "JEAN_DATA_DIR": tmp}
                add_res = subprocess.run(
                    [str(JEAN_DESKTOP.EXE), "remind", "add", "Stretch break", "--in", "4s", "--kind", "timer", "--json"],
                    env=env, capture_output=True, text=True, timeout=15, check=True,
                )
                created = json.loads(add_res.stdout)
                self.assertEqual(created["kind"], "timer")

                due_early = subprocess.run(
                    [str(JEAN_DESKTOP.EXE), "remind", "due", "--json"],
                    env=env, capture_output=True, text=True, timeout=15, check=True,
                )
                self.assertEqual(json.loads(due_early.stdout), [])

                JEAN_DESKTOP.time.sleep(4.2)
                due_now = subprocess.run(
                    [str(JEAN_DESKTOP.EXE), "remind", "due", "--json"],
                    env=env, capture_output=True, text=True, timeout=15, check=True,
                )
                fired = json.loads(due_now.stdout)
                self.assertEqual(len(fired), 1)
                self.assertEqual(fired[0]["message"], "Stretch break")

                due_again = subprocess.run(
                    [str(JEAN_DESKTOP.EXE), "remind", "due", "--json"],
                    env=env, capture_output=True, text=True, timeout=15, check=True,
                )
                self.assertEqual(json.loads(due_again.stdout), [])

        overlay = JEAN_DESKTOP.Overlay()
        try:
            with (
                mock.patch.object(overlay, "_enqueue_speech") as enq_mock,
                mock.patch.object(overlay, "_notify_tray") as tray_mock,
            ):
                overlay._on_reminders_due([{"id": "rem-1", "kind": "timer", "message": "Stretch break"}])
                self.assertEqual(overlay.title.text(), "Timer done")
                self.assertIn("Stretch break", overlay.detail.text())
                enq_mock.assert_called_once()
                tray_mock.assert_called_once()
        finally:
            overlay.close()

    def test_26_everyday_windows_controls_clipboard_redaction_and_screen_consent(self):
        # 1) Secret redaction strips credentials completely.
        raw = "token sk-secret1234567890abcd password=my-secret-pw https://bob:pass123@example.com/a"
        redacted = windows_controls.redact_sensitive(raw)
        self.assertNotIn("sk-secret1234567890abcd", redacted)
        self.assertNotIn("my-secret-pw", redacted)
        self.assertNotIn("pass123", redacted)

        # 2) Command parser handles media, volume, clipboard, windows, and screen ask.
        self.assertEqual(windows_controls.parse_companion_command("pause music"), ("media", "play_pause", None))
        self.assertEqual(windows_controls.parse_companion_command("set volume to 35%"), ("volume_set", 35, None))
        self.assertEqual(windows_controls.parse_companion_command("snap Notepad left"), ("window", "snap_left", "Notepad"))
        self.assertEqual(windows_controls.parse_companion_command("what's on my screen?"), ("screen_ask", None, None))

        overlay = JEAN_DESKTOP.Overlay()
        try:
            # Clipboard read redacts secrets and never writes raw text to activity log.
            fake_cb = mock.MagicMock()
            fake_cb.text.return_value = "my key sk-test1234567890abcdef"
            overlay.activity_lines.clear()
            with (
                mock.patch.object(JEAN_DESKTOP.QApplication, "clipboard", return_value=fake_cb),
                mock.patch.object(overlay, "_speak_async"),
            ):
                overlay.busy = True
                self.assertTrue(overlay._handle_companion_control("Jean, read my clipboard"))
                self.assertNotIn("sk-test1234567890abcdef", overlay.detail.text())
                self.assertIn("[REDACTED]", overlay.detail.text())
                self.assertFalse(any("sk-test1234567890abcdef" in ln for ln in overlay.activity_lines))

            # Consent-gated "what's on my screen?": declining keeps everything offline (no _run_chat).
            with (
                mock.patch.object(JEAN_DESKTOP.QMessageBox, "exec", return_value=QMessageBox.StandardButton.No.value),
                mock.patch.object(overlay, "_run_chat") as chat_mock,
            ):
                overlay._on_screen_observed({"title": "Editor", "hwnd": 1}, "Active window: Editor (code)")
                chat_mock.assert_not_called()

            with (
                mock.patch.object(JEAN_DESKTOP.QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes.value),
                mock.patch.object(overlay, "_run_chat") as chat_mock,
            ):
                overlay._on_screen_observed({"title": "Editor", "hwnd": 1}, "Active window: Editor (code)")
                chat_mock.assert_called_once()
        finally:
            overlay.close()

    def test_27_config_editor_settings_actions_watch_url_and_reactor_preserved(self):
        # 1) Origin validator & atomic TOML editor preserve unrelated [model] and validate round-trip.
        self.assertEqual(config_editor.validate_origin("https://www.youtube.com:443/"), "https://www.youtube.com")
        self.assertEqual(config_editor.validate_origin("http://[::1]:8080"), "http://[::1]:8080")
        for bad in ("javascript:alert(1)", "https://user:pw@youtube.com", "https://youtube.com/watch?v=1"):
            with self.assertRaises(ValueError):
                config_editor.validate_origin(bad)

        with tempfile.TemporaryDirectory(prefix="jean-toml-ed-") as tmp:
            cfg = Path(tmp) / "jean.toml"
            cfg.write_text('config_version = 1\n\n[model]\nmodel = "mercury-3"\n', encoding="utf-8")
            config_editor.save_editable_settings(cfg, {
                "desktop_enabled": True,
                "browser_enabled": True,
                "browser_headless": False,
                "allowed_origins": ["https://www.youtube.com/"],
                "verify_command": "cargo test",
            })
            loaded = config_editor.load_editable_settings(cfg, root_dir=JEAN_DESKTOP.ROOT)
            self.assertTrue(loaded["desktop_enabled"])
            self.assertTrue(loaded["browser_enabled"])
            self.assertFalse(loaded["browser_headless"])
            self.assertEqual(loaded["allowed_origins"], ["https://www.youtube.com"])
            self.assertEqual(loaded["verify_command"], "cargo test")
            self.assertIn('model = "mercury-3"', cfg.read_text(encoding="utf-8"))

        # 2) Valid YouTube watch URL gate & keep-watching handoff in _task_finished.
        self.assertEqual(
            JEAN_DESKTOP.valid_youtube_watch_url("https://www.youtube.com/watch?v=jNQXAC9IVRw"),
            "https://www.youtube.com/watch?v=jNQXAC9IVRw",
        )
        self.assertIsNone(JEAN_DESKTOP.valid_youtube_watch_url("https://www.youtube.com/results?search_query=zoo"))
        self.assertIsNone(JEAN_DESKTOP.valid_youtube_watch_url("https://evil.example/watch?v=123"))

        overlay = JEAN_DESKTOP.Overlay()
        try:
            overlay.keep_watching_youtube = True
            overlay.task_output = [
                "result: Playing Me at the zoo (0.40s -> 1.80s, 320x240)",
                "watch_url: https://www.youtube.com/watch?v=jNQXAC9IVRw",
            ]
            overlay.task_error = ""
            overlay.review_preview = None
            overlay.active_task_id = ""
            fake_task_proc = mock.MagicMock()
            fake_task_proc.canReadLine.return_value = False
            fake_task_proc.bytesAvailable.return_value = 0
            overlay.task_proc = fake_task_proc
            with (
                mock.patch.object(JEAN_DESKTOP.QDesktopServices, "openUrl", return_value=True) as open_url_mock,
                mock.patch.object(overlay, "_speak_async"),
            ):
                overlay._task_finished(0, 0)
                open_url_mock.assert_called_once()
                self.assertEqual(
                    open_url_mock.call_args[0][0].toString(),
                    "https://www.youtube.com/watch?v=jNQXAC9IVRw",
                )

            # 3) Interactive SettingsDialog populates memories, playbooks, and reminders.
            overlay.show_settings()
            dlg = overlay.settings_dialog
            dlg._populate_memory_lists(
                [("f-1", "User likes Rust")],
                [("morning-check", "morning-check · v1")],
                [("rem-1", "[timer] Tea (rem-1)")],
            )
            self.assertEqual(dlg.memory_list.count(), 1)
            self.assertEqual(dlg.playbook_list.count(), 1)
            self.assertEqual(dlg.reminder_list.count(), 1)
            dlg.close()
        finally:
            overlay.close()

        # 4) Guarantee JEAN's main ring Reactor animation code has ZERO git modifications.
        diff_res = subprocess.run(
            ["git", "diff", "-U0", "--", "tools/jean-desktop/jean-desktop.py"],
            cwd=JEAN_DESKTOP.ROOT, capture_output=True, text=True, timeout=10,
        )
        # Check no hunk touches lines 378..557 (original Reactor span).
        for line in diff_res.stdout.splitlines():
            if line.startswith("@@ "):
                # Parse @@ -start,count ...
                old_hdr = line.split(" ")[1]
                start = int(old_hdr[1:].split(",")[0])
                count = int(old_hdr[1:].split(",")[1]) if "," in old_hdr else 1
                end = start + max(count, 1) - 1
                self.assertTrue(
                    end < 378 or start > 556,
                    f"Reactor animation lines 378..556 must never be touched (saw hunk {line})",
                )

    def test_28_browser_goal_approval_guard_skills_ui_and_reactor_intact(self):
        self.assertIn("browser_goal_observation", JEAN_DESKTOP.EXPLICIT_APPROVAL_OPERATIONS)
        overlay = JEAN_DESKTOP.Overlay()
        try:
            # 1) YOLO enabled must NEVER auto-approve browser_goal_observation (or clear open prompt).
            sent_inputs = []
            overlay.task_proc = object()
            overlay.cancel_sent = False
            overlay.yolo.setChecked(True)
            with mock.patch.object(overlay, "_send_task_input", side_effect=sent_inputs.append):
                overlay._ask_approval({
                    "id": 77,
                    "summary": "inspect interactive DOM controls on https://example.com/unknown",
                    "operation": "browser_goal_observation",
                    "tool": "browser.local",
                    "tier": "high",
                    "capabilities": ["browser.drive", "browser.dom_observe"],
                    "timeout_ms": 30000,
                })
                self.assertEqual(sent_inputs, [], "YOLO must not auto-approve browser_goal_observation")
                self.assertIsNotNone(overlay.approval)
                self.assertIn("AWAITING APPROVAL", overlay.status.text())
                overlay.yolo.setChecked(False)
                overlay.yolo.setChecked(True)
                self.app.processEvents()
                self.assertEqual(sent_inputs, [], "_set_yolo must never auto-approve open browser_goal_observation")
                overlay._answer_approval("task denied", overlay.approval)
                self.app.processEvents()
                self.assertEqual(sent_inputs, [{"kind": "approve", "id": 77, "allow": False}])
            overlay.task_proc = None

            # 2) SettingsDialog handles both 3-arg backwards-compatible calls and 4-arg skills updates.
            fake_outputs = {
                ("memory", "list"): ("f-1\t[fact]\tstatus=active\tUser likes Rust\n", ""),
                ("playbook", "list"): ("morning-check\tv1\tmorning check\n", ""),
                ("remind", "list", "--json"): ("[]", ""),
                ("memory", "skills", "--limit", "30"): (
                    "web-catalog-flow\t[web]\tconf=90\ttransfers=2\tsuccesses=3\tWeb catalog search\tInspect DOM then act\n",
                    "",
                ),
            }

            def fake_jean(args, **_kwargs):
                key = tuple(args[1:])
                return fake_outputs.get(key, ("", ""))

            with mock.patch.object(overlay, "_jean", side_effect=fake_jean):
                overlay.show_settings()
                dlg = overlay.settings_dialog
                dlg._populate_memory_lists(
                    [("f-1", "User likes Rust")],
                    [("morning-check", "morning-check · v1")],
                    [],
                )
                self.assertEqual(dlg.skills_btn.text(), "Skills (0)")
                self.assertIn("0 skills", dlg.memory_status.text())

                dlg._populate_memory_lists(
                    [("f-1", "User likes Rust")],
                    [("morning-check", "morning-check · v1")],
                    [("rem-1", "[timer] Tea (rem-1)")],
                    [("web-catalog-flow", "[web] Search & inspect dynamic item (conf=90, transfers=1)")],
                )
                self.assertEqual(dlg.skills_btn.text(), "Skills (1)")
                self.assertIn("1 skill", dlg.memory_status.text())
                self.assertEqual(len(dlg._skills), 1)
                dlg.close()
                self.app.processEvents()

                # 3) load_settings_structured_memory parses skills tab-output and handles forget_skill_by_slug.
                captured = []
                done = JEAN_DESKTOP.threading.Event()

                def on_loaded(mems, pbs, rems, skills):
                    captured.append((mems, pbs, rems, skills))
                    done.set()

                overlay.load_settings_structured_memory(on_loaded)
                self.assertTrue(done.wait(timeout=3.0), "load_settings_structured_memory timed out")
                self.assertEqual(len(captured), 1)
                self.assertEqual(len(captured[0][3]), 1)
                self.assertEqual(captured[0][3][0][0], "web-catalog-flow")
                self.assertIn("[web] Web catalog search", captured[0][3][0][1])

            with mock.patch.object(overlay, "_jean", return_value=("forgotten skill web-catalog-flow\n", "")) as jean_mock:
                msg, ok = overlay.forget_skill_by_slug("web-catalog-flow")
                self.assertTrue(ok)
                self.assertIn("forgotten skill", msg)
                self.assertEqual(jean_mock.call_args[0][0][1:], ["memory", "forget-skill", "--", "web-catalog-flow"])
        finally:
            overlay.close()
            self.app.processEvents()

        # 4) Verify class Reactor in jean-desktop.py still has zero git modifications.
        diff_res = subprocess.run(
            ["git", "diff", "-U0", "--", "tools/jean-desktop/jean-desktop.py"],
            cwd=JEAN_DESKTOP.ROOT, capture_output=True, text=True, timeout=10,
        )
        for line in diff_res.stdout.splitlines():
            if line.startswith("@@ "):
                old_hdr = line.split(" ")[1]
                start = int(old_hdr[1:].split(",")[0])
                count = int(old_hdr[1:].split(",")[1]) if "," in old_hdr else 1
                end = start + max(count, 1) - 1
                self.assertTrue(
                    end < 378 or start > 556,
                    f"Reactor animation lines 378..556 must never be touched (saw hunk {line})",
                )


    def test_23_simple_mode_keeps_the_ring_and_hides_the_extra_controls(self):
        from PyQt6.QtCore import QSettings

        with tempfile.TemporaryDirectory(prefix="jean-experience-") as tmp:
            ini_path = Path(tmp) / "desktop.ini"

            def make_settings(*_args, **_kwargs):
                return QSettings(str(ini_path), QSettings.Format.IniFormat)

            with mock.patch.object(JEAN_DESKTOP, "QSettings", side_effect=make_settings):
                overlay = JEAN_DESKTOP.Overlay()
                try:
                    overlay.show()
                    overlay.card.show()
                    self.app.processEvents()
                    self.assertEqual(overlay.experience, "simple")
                    self.assertFalse(overlay.reactor.isHidden())
                    self.assertFalse(overlay.talk.isHidden())
                    self.assertFalse(overlay.stop_speech.isHidden())
                    self.assertTrue(overlay.mode_btn.isHidden())
                    self.assertTrue(overlay.more_button.isHidden())
                    self.assertFalse(overlay.yolo.isVisible())
                    self.assertTrue(overlay.sections["activity"][1].isHidden())
                    overlay.set_experience("pro")
                    self.app.processEvents()
                    self.assertFalse(overlay.reactor.isHidden())
                    self.assertFalse(overlay.mode_btn.isHidden())
                    overlay.toggle_mode()
                    self.assertEqual(overlay.mode, "task")
                    self.assertFalse(overlay.more_button.isHidden())
                    overlay.set_experience("simple")
                    self.assertEqual(overlay.mode, "smart")
                    self.app.processEvents()
                    self.assertTrue(overlay.mode_btn.isHidden())
                    self.assertFalse(overlay.reactor.isHidden())
                finally:
                    overlay.close()

    def test_24_first_open_guide_shows_once_on_a_fresh_data_dir(self):
        from PyQt6.QtCore import QSettings

        previous = os.environ.get("JEAN_DATA_DIR")
        with tempfile.TemporaryDirectory(prefix="jean-guide-") as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            ini_path = Path(tmp) / "desktop.ini"
            os.environ["JEAN_DATA_DIR"] = str(data)

            def make_settings(*_args, **_kwargs):
                return QSettings(str(ini_path), QSettings.Format.IniFormat)

            try:
                # A background status process can hold the temporary database open on Windows.
                with (
                    mock.patch.object(JEAN_DESKTOP, "QSettings", side_effect=make_settings),
                    mock.patch.object(JEAN_DESKTOP.Overlay, "refresh"),
                ):
                    overlay = JEAN_DESKTOP.Overlay()
                    try:
                        overlay.show()
                        guide = JEAN_DESKTOP.first_guide.maybe_show(overlay)
                        self.app.processEvents()
                        self.assertIsNotNone(guide)
                        self.assertTrue(guide.isVisible())
                        self.assertEqual(guide.heading.text(), "Talk or type")
                        self.assertFalse(guide.picture.pixmap().isNull())
                        self.assertFalse(overlay.reactor.isHidden())
                        self.assertEqual(overlay.experience, "simple")
                        self.assertTrue(overlay.mode_btn.isHidden())
                        self.assertTrue(overlay.more_button.isHidden())
                        seen = [guide.heading.text()]
                        while guide.next.text() != "Done":
                            guide.next.click()
                            self.app.processEvents()
                            seen.append(guide.heading.text())
                            self.assertFalse(guide.picture.pixmap().isNull())
                        self.assertEqual(
                            seen,
                            [
                                "Talk or type",
                                "Simple stays small",
                                "Name a real job",
                                "A model is for new sentences",
                            ],
                        )
                        guide.next.click()
                        self.app.processEvents()
                        self.assertFalse(guide.isVisible())
                        self.assertTrue((data / "first-guide-dismissed").is_file())
                        self.assertFalse(overlay.reactor.isHidden())
                    finally:
                        overlay.close()

                    again = JEAN_DESKTOP.Overlay()
                    try:
                        again.show()
                        repeat = JEAN_DESKTOP.first_guide.maybe_show(again)
                        self.app.processEvents()
                        self.assertIsNone(repeat)
                        self.assertFalse(again.reactor.isHidden())
                        self.assertEqual(again.experience, "simple")
                        self.assertTrue(again.mode_btn.isHidden())
                    finally:
                        again.close()
            finally:
                if previous is None:
                    os.environ.pop("JEAN_DATA_DIR", None)
                else:
                    os.environ["JEAN_DATA_DIR"] = previous


    # Font checks do not need background CLI processes holding the temporary database.
    @mock.patch.object(JEAN_DESKTOP.Overlay, "_jean", return_value=("", ""))
    def test_25_font_point_size_stays_positive(self, _cli):
        from PyQt6.QtCore import qInstallMessageHandler
        from PyQt6.QtGui import QFont
        from PyQt6.QtWidgets import QWidget

        pixel_font = QFont()
        pixel_font.setPixelSize(16)
        self.assertLessEqual(pixel_font.pointSize(), 0)
        self.assertEqual(desktop_panels.positive_point_size(pixel_font), 12)
        self.assertGreater(desktop_panels.repair_font(pixel_font).pointSize(), 0)

        class Unsized:
            def pointSize(self):
                return -1

            def pixelSize(self):
                return 0

        self.assertEqual(desktop_panels.positive_point_size(Unsized(), 0), 10)

        warnings = []

        def capture(_mode, _context, message):
            warnings.append(message)

        previous = os.environ.get("JEAN_DATA_DIR")
        with tempfile.TemporaryDirectory(prefix="jean-font-") as tmp:
            os.environ["JEAN_DATA_DIR"] = tmp
            handler = qInstallMessageHandler(capture)
            try:
                overlay = JEAN_DESKTOP.Overlay()
                try:
                    overlay.show()
                    self.app.processEvents()
                    guide = JEAN_DESKTOP.first_guide.maybe_show(overlay)
                    self.app.processEvents()
                    overlay.show_settings()
                    self.app.processEvents()
                    widgets = [overlay, guide, overlay.settings_dialog]
                    widgets.extend(overlay.findChildren(QWidget))
                    if guide is not None:
                        widgets.extend(guide.findChildren(QWidget))
                    for widget in widgets:
                        if widget is None:
                            continue
                        self.assertGreater(
                            widget.font().pointSize(),
                            0,
                            widget.objectName() or widget.__class__.__name__,
                        )
                finally:
                    if overlay.settings_dialog is not None:
                        overlay.settings_dialog.close()
                    overlay.close()
            finally:
                qInstallMessageHandler(handler)
                if previous is None:
                    os.environ.pop("JEAN_DATA_DIR", None)
                else:
                    os.environ["JEAN_DATA_DIR"] = previous
        self.assertFalse(
            [message for message in warnings if "setPointSize" in message or "Point size" in message],
            warnings,
        )

    def test_26_wake_is_only_on_or_off_and_playback_does_not_block_capture(self):
        from PyQt6.QtCore import QSettings

        with tempfile.TemporaryDirectory(prefix="jean-wake-") as tmp:
            ini_path = Path(tmp) / "desktop.ini"

            def make_settings(*_args, **_kwargs):
                return QSettings(str(ini_path), QSettings.Format.IniFormat)

            with mock.patch.object(JEAN_DESKTOP, "QSettings", side_effect=make_settings):
                overlay = JEAN_DESKTOP.Overlay()
                try:
                    overlay.wake_timer.stop()
                    overlay.anim.stop()
                    loud = mock.Mock()
                    loud.wake_playback_peak.return_value = 0.9
                    loud.microphone.return_value = "mic"
                    overlay.playback_meter = loud
                    overlay.wake_button.blockSignals(True)
                    overlay.wake_button.setChecked(True)
                    overlay.wake_button.setText("Wake: On")
                    overlay.wake_button.blockSignals(False)

                    overlay.speaking_proc = object()
                    overlay.tick()
                    self.assertEqual(overlay.wake_button.text(), "Wake: On")
                    loud.wake_playback_peak.assert_called()

                    overlay.speaking_proc = None
                    overlay.tick()
                    self.assertEqual(overlay.wake_button.text(), "Wake: On")

                    overlay.wake_button.setChecked(False)
                    overlay.tick()
                    self.assertEqual(overlay.wake_button.text(), "Wake: Off")
                    self.assertNotIn("Playback", overlay.wake_button.text())

                    overlay.wake_button.blockSignals(True)
                    overlay.wake_button.setChecked(True)
                    overlay.wake_button.setText("Wake: On")
                    overlay.wake_button.blockSignals(False)
                    overlay.listening = False
                    overlay.busy = False
                    overlay.voice_turn = None
                    overlay.approval = None
                    overlay.task_proc = None
                    overlay.speaking_proc = None

                    class EmptyOut:
                        def __enter__(self):
                            return self

                        def __exit__(self, *_args):
                            return False

                        def __iter__(self):
                            return iter(())

                    proc = mock.Mock()
                    proc.stdout = EmptyOut()
                    proc.wait.return_value = 0
                    proc.poll.return_value = 0
                    proc.returncode = 0
                    real_popen = JEAN_DESKTOP.subprocess.Popen

                    def popen(argv, *args, **kwargs):
                        if list(argv[:1]) == ["capture"]:
                            return proc
                        return real_popen(argv, *args, **kwargs)

                    with (
                        mock.patch.object(
                            JEAN_DESKTOP.voice_bench, "capture_command",
                            return_value=(["capture"], tmp),
                        ),
                        mock.patch.object(JEAN_DESKTOP.subprocess, "Popen", side_effect=popen),
                        mock.patch.object(JEAN_DESKTOP.threading, "Thread") as thread,
                    ):
                        overlay.toggle_listen()
                        self.assertTrue(overlay.listening)
                        thread.return_value.start.assert_called()
                        turn = overlay.voice_turn
                        overlay.voice_turn = None
                        overlay.listening = False
                        overlay.capture_proc = None
                        if turn is not None:
                            turn.directory.cleanup()

                        captured = []
                        overlay._start_capture = lambda **kwargs: captured.append(kwargs)
                        overlay.voice_session = True
                        overlay.voice_reply = None
                        overlay._sync_wake_listener()
                        self.assertEqual(captured, [{"conversational": True}])

                    heard = mock.Mock()
                    heard.readAllStandardOutput.return_value = b"WAKE\n"
                    heard.readAllStandardError.return_value = b""
                    overlay.wake_proc = heard
                    overlay.wake_approval = None
                    overlay.voice_session = False
                    overlay.voice_turn = None
                    overlay.busy = False
                    overlay.task_proc = None
                    overlay.approval = None
                    overlay.speaking_proc = None
                    overlay.listening = False
                    def begin_capture(**kwargs):
                        captured.append(kwargs)
                        overlay.voice_turn = object()

                    overlay._start_capture = begin_capture
                    with mock.patch.object(overlay, "_speak_async") as speak:
                        overlay._wake_finished(heard, 0)
                    self.assertEqual(captured, [{"conversational": True}] * 2)
                    self.assertTrue(overlay.voice_session)
                    speak.assert_not_called()
                    self.assertEqual(overlay.wake_button.text(), "Wake: On")
                finally:
                    overlay.voice_turn = None
                    overlay.listening = False
                    overlay.task_proc = None
                    overlay.close()


if __name__ == "__main__":
    unittest.main()
