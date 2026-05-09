#!/usr/bin/env python3
"""
Chrome Tab Recorder
===================
Records individual Chrome windows to separate MP4 files (H.264 + AAC).
Uses the OS screen-capture API – NOT Chrome's built-in capture API.

OS support
----------
  macOS   – Quartz CGWindowListCopyWindowInfo (primary) + AppleScript titles
  Linux   – XSHM / XRandR via mss + xdotool for window geometry
  Windows – DXGI Desktop Duplication via mss + pygetwindow

Audio
-----
  Captures from an OS loopback / monitor device (e.g. BlackHole on macOS,
  PulseAudio monitor on Linux, Stereo Mix on Windows) so you get the tab's
  actual audio rather than the microphone.

Dependencies (see requirements.txt):
  mss, opencv-python, numpy, sounddevice, soundfile
  macOS extra: pyobjc-framework-Quartz  (pip install pyobjc-framework-Quartz)
  Linux extra: xdotool  (apt install xdotool)
  Windows extra: pygetwindow
"""

import os
import re
import sys
import time
import queue
import shutil
import signal
import logging
import platform
import threading
import subprocess
import argparse
from pathlib import Path
from datetime import datetime
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any

import cv2
import mss
import numpy as np
import sounddevice as sd
import soundfile as sf

# ── platform ────────────────────────────────────────────────────────────────
OS = platform.system()   # 'Linux', 'Darwin', 'Windows'

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s  %(name)s – %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("TabRecorder")


# ═══════════════════════════════════════════════════════════════════════════
# Data structures
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class WindowInfo:
    """One recordable OS window."""
    window_id: Any       # int (Quartz wid / xdotool id) or str
    title: str           # display label – may include " [Window N]" suffix
    pid: int
    x: int
    y: int
    width: int
    height: int


@dataclass
class RecordingSession:
    win: WindowInfo
    output_path: Path
    fps: int
    sample_rate: int
    audio_device: Optional[int]

    # runtime
    _video_q: queue.Queue = field(default_factory=queue.Queue)
    _audio_chunks: list   = field(default_factory=list)
    _running: bool        = False
    _vid_thread: Any      = None
    _aud_stream: Any      = None
    _lock: Any            = field(default_factory=threading.Lock)

    # ── lifecycle ─────────────────────────────────────────────────────────

    def start(self):
        self._running = True
        self._vid_thread = threading.Thread(
            target=self._capture_video,
            daemon=True,
            name=f"vid:{self.win.title[:25]}",
        )
        self._vid_thread.start()
        self._start_audio()
        log.info("▶  %s", self.output_path.name)

    def stop(self):
        self._running = False
        if self._aud_stream:
            try:
                self._aud_stream.stop()
                self._aud_stream.close()
            except Exception:
                pass
        if self._vid_thread:
            self._vid_thread.join(timeout=6)
        log.info("⏹  %s", self.output_path.name)

    # ── video ─────────────────────────────────────────────────────────────

    def _capture_video(self):
        region = {
            "top":    self.win.y,
            "left":   self.win.x,
            "width":  self.win.width,
            "height": self.win.height,
        }
        interval = 1.0 / self.fps
        with mss.mss() as sct:
            while self._running:
                t0 = time.monotonic()
                try:
                    shot = sct.grab(region)
                    frame = np.array(shot)[:, :, :3]   # BGRA → BGR
                    self._video_q.put(frame)
                except Exception as exc:
                    log.warning("Frame error: %s", exc)
                gap = interval - (time.monotonic() - t0)
                if gap > 0:
                    time.sleep(gap)

    # ── audio ─────────────────────────────────────────────────────────────

    def _audio_cb(self, indata, frames, time_info, status):
        if status:
            log.debug("Audio cb: %s", status)
        with self._lock:
            self._audio_chunks.append(indata.copy())

    def _start_audio(self):
        if self.audio_device is None:
            return
        try:
            self._aud_stream = sd.InputStream(
                samplerate=self.sample_rate,
                channels=2,
                dtype="float32",
                device=self.audio_device,
                callback=self._audio_cb,
                blocksize=1024,
            )
            self._aud_stream.start()
        except Exception as exc:
            log.warning("Audio unavailable (%s) – video-only mode.", exc)

    # ── save ──────────────────────────────────────────────────────────────

    def save(self):
        out   = self.output_path
        tmp_v = out.with_suffix(".tmp.avi")
        tmp_a = out.with_suffix(".tmp.wav")

        frames = []
        while not self._video_q.empty():
            frames.append(self._video_q.get_nowait())

        if not frames:
            log.error("No frames captured for '%s'", self.win.title)
            return

        h, w = frames[0].shape[:2]
        vw = cv2.VideoWriter(
            str(tmp_v),
            cv2.VideoWriter_fourcc(*"XVID"),
            self.fps,
            (w, h),
        )
        for f in frames:
            vw.write(f)
        vw.release()
        log.info("  video: %d frames @ %dx%d", len(frames), w, h)

        has_audio = False
        with self._lock:
            chunks = list(self._audio_chunks)
        if chunks:
            audio = np.concatenate(chunks, axis=0)
            sf.write(str(tmp_a), audio, self.sample_rate)
            has_audio = True
            log.info("  audio: %.1f s", len(audio) / self.sample_rate)

        _ffmpeg_mux(tmp_v, tmp_a if has_audio else None, out)
        tmp_v.unlink(missing_ok=True)
        if has_audio:
            tmp_a.unlink(missing_ok=True)
        log.info("✔  Saved → %s", out)


# ═══════════════════════════════════════════════════════════════════════════
# FFmpeg helper
# ═══════════════════════════════════════════════════════════════════════════

def _ffmpeg_mux(video: Path, audio: Optional[Path], output: Path):
    if not shutil.which("ffmpeg"):
        log.warning("ffmpeg not found – saving as .avi (no audio mux).")
        shutil.copy(video, output.with_suffix(".avi"))
        return
    cmd = ["ffmpeg", "-y", "-i", str(video)]
    if audio:
        cmd += [
            "-i", str(audio),
            "-c:v", "libx264", "-preset", "fast", "-crf", "22",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest",
        ]
    else:
        cmd += ["-c:v", "libx264", "-preset", "fast", "-crf", "22"]
    cmd.append(str(output))
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        log.error("ffmpeg:\n%s", r.stderr[-2000:])


# ═══════════════════════════════════════════════════════════════════════════
# macOS window discovery
# ═══════════════════════════════════════════════════════════════════════════

def _macos_quartz_windows() -> List[Dict]:
    """
    Use Quartz CGWindowListCopyWindowInfo to get every on-screen Chrome
    window with pixel-accurate geometry.

    Returns list of dicts: {wid, pid, x, y, width, height}
    Listed in front-to-back (z-order) – same order as Chrome's window list.
    """
    try:
        from Quartz import (
            CGWindowListCopyWindowInfo,
            kCGWindowListOptionOnScreenOnly,
            kCGNullWindowID,
        )
    except ImportError:
        return []

    info_list = CGWindowListCopyWindowInfo(
        kCGWindowListOptionOnScreenOnly, kCGNullWindowID
    )
    if not info_list:
        return []

    chrome_names = {"google chrome", "chromium"}
    results = []
    for w in info_list:
        owner = (w.get("kCGWindowOwnerName") or "").lower()
        if owner not in chrome_names:
            continue
        # layer 0 = normal windows; skip overlays / child windows
        if w.get("kCGWindowLayer", 99) != 0:
            continue
        bounds = w.get("kCGWindowBounds", {})
        width  = int(bounds.get("Width",  0))
        height = int(bounds.get("Height", 0))
        if width < 200 or height < 150:
            continue   # skip tiny helper / DevTools detach bars etc.
        results.append({
            "wid":    int(w.get("kCGWindowNumber", 0)),
            "pid":    int(w.get("kCGWindowOwnerPID", 0)),
            "x":      int(bounds.get("X", 0)),
            "y":      int(bounds.get("Y", 0)),
            "width":  width,
            "height": height,
        })
    return results   # already front-to-back


def _macos_applescript_titles() -> List[str]:
    """
    Ask Google Chrome for the active-tab title of every window,
    in front-to-back z-order (same order Quartz uses).

    Returns a plain list of strings, one per Chrome window.
    Duplicate titles are preserved – disambiguation happens in the caller.
    """
    script = r"""
tell application "Google Chrome"
    set out to {}
    repeat with w in windows
        try
            set t to title of (active tab of w)
        on error
            set t to "Chrome Window"
        end try
        set end of out to t
    end repeat
    return out
end tell
"""
    try:
        raw = subprocess.check_output(
            ["osascript", "-e", script],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=10,
        ).strip()
    except Exception as exc:
        log.warning("AppleScript titles failed: %s", exc)
        return []

    # osascript returns a comma-space-separated list for arrays.
    # Titles that themselves contain ", " will be mis-split here, but that
    # is an acceptable trade-off; the windows are still identified by geometry.
    return [t.strip() for t in raw.split(", ") if t.strip()]


def _get_chrome_windows_macos() -> List[WindowInfo]:
    """
    Merge Quartz geometry (accurate, no titles) with AppleScript titles
    (in matching front-to-back order) to produce complete WindowInfo objects.

    Falls back to a pure-AppleScript path when pyobjc is absent.
    """
    quartz = _macos_quartz_windows()
    titles = _macos_applescript_titles()

    # ── Quartz path (preferred) ───────────────────────────────────────────
    if quartz:
        windows: List[WindowInfo] = []
        for idx, q in enumerate(quartz):
            # Match title by position; fall back to generic label
            title = (
                titles[idx]
                if idx < len(titles) and titles[idx]
                else f"Chrome Window {idx + 1}"
            )
            windows.append(WindowInfo(
                window_id=q["wid"],
                title=title,
                pid=q["pid"],
                x=q["x"],
                y=q["y"],
                width=q["width"],
                height=q["height"],
            ))
        return windows

    # ── AppleScript-only fallback (no pyobjc) ────────────────────────────
    log.warning(
        "pyobjc not found – geometry from AppleScript (may be less accurate). "
        "Install with: pip install pyobjc-framework-Quartz"
    )
    script_bounds = r"""
tell application "Google Chrome"
    set out to {}
    repeat with w in windows
        set b to bounds of w
        try
            set t to title of (active tab of w)
        on error
            set t to "Chrome Window"
        end try
        set end of out to (t & "|||" & (item 1 of b) & "," & (item 2 of b) & "," & ¬
            ((item 3 of b) - (item 1 of b)) & "," & ((item 4 of b) - (item 2 of b)))
    end repeat
    return out
end tell
"""
    try:
        raw = subprocess.check_output(
            ["osascript", "-e", script_bounds],
            text=True, stderr=subprocess.DEVNULL, timeout=10,
        ).strip()
    except Exception as exc:
        log.error("AppleScript bounds failed: %s", exc)
        return []

    windows = []
    # AppleScript joins list items with ", " – but we used "|||" as our own
    # delimiter so splitting on ", " then re-joining on "|||" is safe.
    joined = raw
    for idx, item in enumerate(joined.split(", ")):
        if "|||" not in item:
            continue
        title_part, coords_part = item.split("|||", 1)
        try:
            x, y, w, h = [int(v.strip()) for v in coords_part.split(",")]
        except ValueError:
            continue
        windows.append(WindowInfo(
            window_id=str(idx),
            title=title_part.strip() or f"Chrome Window {idx + 1}",
            pid=0,
            x=x, y=y, width=w, height=h,
        ))
    return windows


# ═══════════════════════════════════════════════════════════════════════════
# Linux window discovery
# ═══════════════════════════════════════════════════════════════════════════

def _get_chrome_windows_linux() -> List[WindowInfo]:
    for class_name in ("chrome", "chromium"):
        try:
            ids_raw = subprocess.check_output(
                ["xdotool", "search", "--class", class_name],
                text=True, stderr=subprocess.DEVNULL,
            ).strip().split()
            break
        except FileNotFoundError:
            log.error("xdotool not found. Install: sudo apt install xdotool")
            return []
        except subprocess.CalledProcessError:
            ids_raw = []
    else:
        return []

    windows = []
    for wid in ids_raw:
        try:
            geom_raw = subprocess.check_output(
                ["xdotool", "getwindowgeometry", "--shell", wid],
                text=True, stderr=subprocess.DEVNULL,
            )
            info = dict(
                line.split("=", 1)
                for line in geom_raw.strip().splitlines()
                if "=" in line
            )
            title = subprocess.check_output(
                ["xdotool", "getwindowname", wid],
                text=True, stderr=subprocess.DEVNULL,
            ).strip()
            pid_s = subprocess.check_output(
                ["xdotool", "getwindowpid", wid],
                text=True, stderr=subprocess.DEVNULL,
            ).strip()
            w = int(info.get("WIDTH", 0))
            h = int(info.get("HEIGHT", 0))
            if w < 100 or h < 100:
                continue
            windows.append(WindowInfo(
                window_id=wid,
                title=title,
                pid=int(pid_s),
                x=int(info.get("X", 0)),
                y=int(info.get("Y", 0)),
                width=w,
                height=h,
            ))
        except Exception as exc:
            log.debug("Skip xdotool window %s: %s", wid, exc)
    return windows


# ═══════════════════════════════════════════════════════════════════════════
# Windows (OS) window discovery
# ═══════════════════════════════════════════════════════════════════════════

def _get_chrome_windows_windows() -> List[WindowInfo]:
    try:
        import pygetwindow as gw
        wins = gw.getWindowsWithTitle("Google Chrome")
        return [
            WindowInfo(
                window_id=str(w._hWnd),
                title=w.title or f"Chrome Window {i + 1}",
                pid=0,
                x=w.left, y=w.top,
                width=w.width, height=w.height,
            )
            for i, w in enumerate(wins)
            if w.width > 100 and w.height > 100
        ]
    except Exception as exc:
        log.error("pygetwindow error: %s", exc)
        return []


# ═══════════════════════════════════════════════════════════════════════════
# Public entry point: get all Chrome windows (with dedup labels)
# ═══════════════════════════════════════════════════════════════════════════

def get_chrome_windows() -> List[WindowInfo]:
    if OS == "Darwin":
        wins = _get_chrome_windows_macos()
    elif OS == "Linux":
        wins = _get_chrome_windows_linux()
    elif OS == "Windows":
        wins = _get_chrome_windows_windows()
    else:
        log.error("Unsupported OS: %s", OS)
        return []

    # Disambiguate windows that share the same title (e.g. two YouTube tabs)
    # by appending " [Window 1]", " [Window 2]", …
    count: Dict[str, int] = {}
    for w in wins:
        count[w.title] = count.get(w.title, 0) + 1

    dupes = {t for t, n in count.items() if n > 1}
    running: Dict[str, int] = {}
    for w in wins:
        if w.title in dupes:
            running[w.title] = running.get(w.title, 0) + 1
            w.title = f"{w.title} [Window {running[w.title]}]"

    return wins


# ═══════════════════════════════════════════════════════════════════════════
# Audio helpers
# ═══════════════════════════════════════════════════════════════════════════

def list_audio_inputs() -> List[tuple]:
    return [
        (i, d)
        for i, d in enumerate(sd.query_devices())
        if d["max_input_channels"] > 0
    ]


def auto_loopback() -> Optional[int]:
    keywords = [
        "monitor", "loopback", "blackhole", "soundflower",
        "virtual", "stereo mix", "what u hear", "wave out",
    ]
    for i, d in enumerate(sd.query_devices()):
        name = d["name"].lower()
        if d["max_input_channels"] > 0 and any(k in name for k in keywords):
            log.info("Auto-detected loopback [%d]: %s", i, d["name"])
            return i
    return None


# ═══════════════════════════════════════════════════════════════════════════
# Interactive prompts
# ═══════════════════════════════════════════════════════════════════════════

def prompt_windows(wins: List[WindowInfo]) -> List[WindowInfo]:
    if not wins:
        print("\n[!] No Chrome windows found.")
        if OS == "Darwin":
            print("    → Make sure Chrome is open.")
            print("    → Grant Screen Recording permission:")
            print("      System Settings → Privacy & Security → Screen Recording")
            print("      then enable your Terminal app and relaunch it.\n")
        return []

    print("\n╔══════════════════════════════════════════════════════════════╗")
    print("║  Chrome Windows Detected                                     ║")
    print("╠══════════════════════════════════════════════════════════════╣")
    for i, w in enumerate(wins):
        print(f"║  [{i}]  {w.title[:56]:<56} ║")
        print(f"║        {w.width}×{w.height}  @ ({w.x}, {w.y}){'':>28} ║")
    print("╚══════════════════════════════════════════════════════════════╝")
    print("  Enter indices (e.g. 0,1) or 'all'")
    raw = input("  Selection: ").strip()

    if raw.lower() == "all":
        return wins
    try:
        idxs = [int(x.strip()) for x in raw.split(",")]
        return [wins[i] for i in idxs if 0 <= i < len(wins)]
    except (ValueError, IndexError):
        print("Invalid selection.")
        return []


def prompt_audio(default: Optional[int]) -> Optional[int]:
    inputs = list_audio_inputs()
    print("\n╔══════════════════════════════════════════════════════════════╗")
    print("║  Audio Input Devices                                         ║")
    print("╠══════════════════════════════════════════════════════════════╣")
    for i, d in inputs:
        tag = " ◄ auto" if i == default else ""
        print(f"║  [{i:>2}]  {d['name'][:48]:<48}{tag:<7} ║")
    print("╠══════════════════════════════════════════════════════════════╣")
    print("║  [ n]  No audio                                              ║")
    print("╚══════════════════════════════════════════════════════════════╝")

    hint = f"(default={default}) " if default is not None else ""
    raw = input(f"  Device index {hint}or n: ").strip()

    if raw.lower() == "n":
        return None
    if raw == "" and default is not None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


# ═══════════════════════════════════════════════════════════════════════════
# Orchestrator
# ═══════════════════════════════════════════════════════════════════════════

def run(args):
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    log.info("Scanning Chrome windows…")
    all_wins = get_chrome_windows()

    if args.list_windows:
        print(f"\n{len(all_wins)} Chrome window(s) found:")
        for w in all_wins:
            print(f"  id={w.window_id}  {w.width}×{w.height}  pid={w.pid}  \"{w.title}\"")
        sys.exit(0)

    selected = all_wins if args.all else prompt_windows(all_wins)
    if not selected:
        sys.exit(0)

    if args.no_audio:
        audio_device = None
    elif args.audio_device is not None:
        audio_device = args.audio_device
    else:
        audio_device = prompt_audio(auto_loopback())

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    sessions: List[RecordingSession] = []
    for w in selected:
        safe = re.sub(r"[^\w\- ]", "_", w.title)[:60].strip()
        sessions.append(RecordingSession(
            win=w,
            output_path=output_dir / f"{timestamp}_{safe}.mp4",
            fps=args.fps,
            sample_rate=args.sample_rate,
            audio_device=audio_device,
        ))

    print(f"\n  Recording {len(sessions)} window(s). Press Ctrl+C to stop.\n")
    for s in sessions:
        s.start()

    stop_evt = threading.Event()

    def _stop(sig, _frame):
        print("\n  Stopping…")
        stop_evt.set()

    signal.signal(signal.SIGINT,  _stop)
    signal.signal(signal.SIGTERM, _stop)

    if args.duration:
        log.info("Auto-stop in %d s", args.duration)
        stop_evt.wait(timeout=args.duration)
    else:
        stop_evt.wait()

    print("\n  Encoding…\n")
    for s in sessions:
        s.stop()

    threads = [threading.Thread(target=s.save) for s in sessions]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    print(f"\n  All done → {output_dir.resolve()}\n")


# ═══════════════════════════════════════════════════════════════════════════
# CLI
# ═══════════════════════════════════════════════════════════════════════════

def _parser():
    p = argparse.ArgumentParser(
        description="Record Chrome windows to separate MP4s (OS screen-capture APIs)"
    )
    p.add_argument("-o", "--output-dir",  default="recordings",
                   help="Output directory (default: ./recordings)")
    p.add_argument("--fps",               type=int, default=30)
    p.add_argument("--sample-rate",       type=int, default=44100)
    p.add_argument("--audio-device",      type=int, default=None,
                   help="Audio input device index (skip prompt)")
    p.add_argument("--no-audio",          action="store_true")
    p.add_argument("--all",               action="store_true",
                   help="Record all Chrome windows without prompting")
    p.add_argument("--duration",          type=int, default=None,
                   help="Auto-stop after N seconds")
    p.add_argument("--list-windows",      action="store_true")
    p.add_argument("--list-audio",        action="store_true")
    return p


def main():
    args = _parser().parse_args()
    if args.list_audio:
        print("\nAudio input devices:")
        for i, d in list_audio_inputs():
            print(f"  [{i:>2}]  {d['name']}  ({d['max_input_channels']} ch)")
        sys.exit(0)
    run(args)


if __name__ == "__main__":
    main()