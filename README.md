# CapX

CapX is a cross-platform Python tool that records individual Google Chrome windows into separate MP4 files with synchronized system audio.

Supports:

* macOS (Quartz + AppleScript)
* Linux (xdotool + mss)
* Windows (DXGI + pygetwindow)

Unlike browser extensions, CapX captures the actual OS window using native screen-capture APIs.

---

# Features

* Record one or multiple Chrome windows simultaneously
* Save each window to its own MP4 file
* Capture system/tab audio through loopback devices
* Cross-platform support (macOS / Linux / Windows)
* Automatic FFmpeg muxing (H.264 + AAC)
* Interactive terminal UI
* Auto-detect loopback audio devices
* Optional timed recordings
* Window title disambiguation for duplicate tabs

---

# Requirements

## Python

* Python 3.9+

## FFmpeg

FFmpeg must be installed and available in your system PATH.

### macOS

```bash
brew install ffmpeg
```

### Linux

```bash
sudo apt install ffmpeg
```

### Windows

Download from:

* [https://ffmpeg.org/download.html](https://ffmpeg.org/download.html)

---

# Installation

Clone the repository:

```bash
git clone https://github.com/LakshendraSingh/CapX.git
cd capx
```

Install Python dependencies:

```bash
pip install -r requirements.txt
```

---

# Platform-Specific Setup

## macOS

Install Quartz bindings:

```bash
pip install pyobjc-framework-Quartz
```

Grant Screen Recording permission:

```text
System Settings → Privacy & Security → Screen Recording
```

Enable your terminal application and restart it.

### Audio Loopback (Required for tab audio)

Install a virtual audio device such as:

* BlackHole
* Soundflower

BlackHole example:

```bash
brew install blackhole-2ch
```

---

## Linux

Install required system packages:

```bash
sudo apt install xdotool ffmpeg
```

For audio capture, use PulseAudio monitor devices.

Example monitor device names:

```text
Monitor of Built-in Audio Analog Stereo
```

---

## Windows

Install:

```bash
pip install pygetwindow
```

For system audio recording, enable:

```text
Stereo Mix
```

or another loopback-capable input device.

---

# Usage

## Interactive Mode

```bash
python recorder.py
```

The script will:

1. Detect Chrome windows
2. Let you select windows
3. Let you select an audio device
4. Begin recording until Ctrl+C

---

## Record All Chrome Windows

```bash
python recorder.py --all
```

---

## Disable Audio

```bash
python recorder.py --no-audio
```

---

## Auto Stop After N Seconds

```bash
python recorder.py --duration 60
```

---

## Custom FPS

```bash
python recorder.py --fps 60
```

---

## Custom Output Directory

```bash
python recorder.py -o recordings
```

---

## List Chrome Windows

```bash
python recorder.py --list-windows
```

---

## List Audio Devices

```bash
python recorder.py --list-audio
```

---

# Command-Line Options

| Option             | Description                  |
| ------------------ | ---------------------------- |
| `-o, --output-dir` | Output directory             |
| `--fps`            | Recording FPS                |
| `--sample-rate`    | Audio sample rate            |
| `--audio-device`   | Audio input device index     |
| `--no-audio`       | Disable audio recording      |
| `--all`            | Record all Chrome windows    |
| `--duration`       | Auto-stop after N seconds    |
| `--list-windows`   | List detected Chrome windows |
| `--list-audio`     | List available audio devices |

---

# Output

Recordings are saved as:

```text
recordings/YYYYMMDD_HHMMSS_<window-title>.mp4
```

Example:

```text
recordings/20260510_193000_YouTube_-_Live_Stream.mp4
```

---

# How It Works

## Video Capture

Uses:

* `mss`
* Native OS screen APIs

Platform-specific methods:

| OS      | Method                            |
| ------- | --------------------------------- |
| macOS   | Quartz CGWindowListCopyWindowInfo |
| Linux   | X11 + xdotool                     |
| Windows | DXGI Desktop Duplication          |

---

## Audio Capture

Uses:

* `sounddevice`
* Loopback/monitor devices

Audio is temporarily written to WAV and then muxed with video using FFmpeg.

---

# Dependencies

Core dependencies:

* mss
* opencv-python
* numpy
* sounddevice
* soundfile

See `requirements.txt` for details.

---

# Example Workflow

```bash
python recorder.py
```

Example output:

```text
Chrome Windows Detected

[0] YouTube - Live Stream
[1] Google Meet
[2] Docs - Notes

Selection: 0,1
```

Then choose an audio device and recording begins.

Stop with:

```text
Ctrl+C
```

---

# Troubleshooting

## macOS: No windows detected

Make sure:

* Chrome is running
* Screen Recording permission is enabled
* Terminal was restarted after enabling permissions

---

## No audio recorded

Check:

* Loopback/monitor device is installed
* Correct audio device selected
* Device supports input channels

Use:

```bash
python recorder.py --list-audio
```

---

## FFmpeg not found

Install FFmpeg and ensure it is in PATH:

```bash
ffmpeg -version
```

---

# Notes

* This records OS-level windows, not browser tabs directly.
* Minimized windows may not capture correctly depending on OS behavior.
* DRM-protected content may appear black.
* Performance depends on screen resolution and FPS.

---

# Acknowledgements

Built with:

* OpenCV
* MSS
* FFmpeg
* NumPy
* SoundDevice
* SoundFile
