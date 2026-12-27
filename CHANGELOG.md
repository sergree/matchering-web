# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## 1.0.1 - 2026-12-27

### Changed

- Help now links directly to the [Matchering FAQ](https://sergree.github.io/matchering/docs/faq.html).
- Browser shows three startup steps after the audio engine finishes downloading.

## 1.0.0 - 2026-12-27

**Upgrading from 0.1.x?** Save your masters first. [Updating Docker](README.md#update-with-docker) reuses the same volume, but sessions and temporary files from the old app won't carry over.

### Added

- Browser runs Matchering in a tab using WebAssembly. Once the engine loads, you can master one mix with up to three references offline.
- Run Local with `uvx matchering-web`. The Docker image now supports both amd64 and arm64.
- Master an album in Local using the same references for each mix. Download finished tracks as you go or get the album as a ZIP. Cancelling keeps completed masters.
- Save a reference profile in either edition and reuse it in both.
- Adjust EQ strength, turn off dither or export an extra 32-bit float WAV without limiting or normalization.
- Open Details to compare loudness, inspect the applied EQ and see how much the limiter reduced the peaks.
- If the connection drops after you press **Master** in Local, refresh the tab and retry the same request.
- Check for updates in Local from the version display.
- Control Local from scripts with the [HTTP API](API.md).

### Changed

- Choose files on the two reels, then press **Master** when you're ready. Adding a reference no longer starts the job.
- The A/B player shows a waveform. Click it to jump to a different part of the preview.
- Local uses Matchering 2.1 and decodes audio with SoundFile. The Docker image no longer includes FFmpeg. Use WAV, FLAC or MP3.

### Removed

- The old Django API under `/api/`. Update scripts to use `/api/v1/`.
