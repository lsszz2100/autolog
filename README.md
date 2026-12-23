# AutoLog (오토로그)

[English](README.md) · [한국어](README.ko.md) · [简体中文](README.zh.md) · [日本語](README.ja.md)

A Windows desktop app that helps you write and publish blog posts. AI drafts, cover thumbnails, scheduled publishing, sponsored-review articles and short-form clips, all in one window.

## Numbered subheadings

Use a space after one or two digits and a closing parenthesis, as in `3) 준비물`. Template numbering keeps the parenthesis. Leading emoji are removed from headings.

[2026-12-23](docs/ACTIVITY.md) · [MIT](LICENSE)

> **Language note** — the app UI and its output are in Korean; this README is the English introduction. Program updates are distributed from [autolog-releases](https://github.com/lsszz2100/autolog-releases).

## Features

- **AI drafts** — pick a keyword and a post style (informational, review, tips) and get a draft of 1,500+ characters.
- **Cover thumbnail** — generates a 1:1 card-style cover image automatically.
- **Scheduled publishing** — queue several posts and publish them in order at the times you choose.
- **Sponsored reviews** — drafts written to a brand's guide, photo and video ordering, and formatting (bold, highlighter, subheads).
- **Short-form clips** — turn uploaded photos and videos into a 9:16 vertical video with Korean subtitles and Korean narration.
- **Publishing log** — keeps the date, title and link of every post you published.

## Running from source

- Windows: `run.bat` (installs the required packages and Chromium on first run; `setup.bat` installs the environment only)
- Linux / WSL / Mac: `./start.sh` (environment only: `./setup.sh`)

The dashboard opens at `http://127.0.0.1:8765`. Browser mode: `python app.py --browser`

## Building the installer (Windows)

- Supported OS: Windows 10/11 64-bit
- Requires: Python 3.12, Inno Setup 6 (`winget install JRSoftware.InnoSetup`)
- Build: `packaging\build_installer.bat` → the installer is written to `packaging\output\`
- User data is stored under `%LOCALAPPDATA%`; passwords and API keys are kept in Windows Credential Manager.

## License

[MIT](LICENSE)
