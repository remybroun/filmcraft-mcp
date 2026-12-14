<p align="center">
  <img src="./assets/filmcraft.png" alt="FilmCraft" height="96">
</p>

<h1 align="center">filmcraft-mcp</h1>

<p align="center">
  <sub>Unofficial. Not made by, endorsed by, or affiliated with the FilmCraft / ArtCraft team.</sub>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/MCP-server-1F1F1F?style=for-the-badge&logo=modelcontextprotocol&logoColor=white" alt="MCP server">
  <img src="https://img.shields.io/badge/tools-22-1F1F1F?style=for-the-badge" alt="22 tools">
  <img src="https://img.shields.io/badge/dependencies-0-3FB950?style=for-the-badge" alt="Zero dependencies">
</p>

<p align="center">
  <a href="./LICENSE"><img src="https://img.shields.io/github/license/remybroun/filmcraft-mcp?color=blue" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/python-%E2%89%A5%203.9-3776AB?logo=python&logoColor=white" alt="Python 3.9 or later">
  <img src="https://img.shields.io/badge/macOS-only-000000?logo=apple&logoColor=white" alt="macOS">
  <img src="https://img.shields.io/badge/FilmCraft-%E2%89%A5%200.21-7B61FF" alt="FilmCraft 0.21 or later">
  <img src="https://img.shields.io/badge/ffmpeg-required-007808?logo=ffmpeg&logoColor=white" alt="ffmpeg required">
  <img src="https://img.shields.io/badge/Claude-Code-D97757?logo=claude&logoColor=white" alt="Claude Code">
</p>

An [MCP](https://modelcontextprotocol.io) server that lets Claude (or any MCP client) edit video in
[FilmCraft](https://github.com/storytold/filmcraft), the open source desktop video editor: build a
timeline from your clips, cut and trim, add effects, transitions, titles and fades, mix audio, grade
with LUT looks, export, and check the result.

> **Status: working, tested with FilmCraft 0.21.1.** Edits go through FilmCraft's own project file,
> so they are exact and fast; the UI is driven only to look, save and export. Read [Limits](#limits)
> before relying on drag and drop.

---

## Contents

- [Install](#install)
- [Quick start](#quick-start)
- [How it works](#how-it-works)
- [Tools](#tools)
- [Edit operations](#edit-operations)
- [Looks](#looks)
- [Limits](#limits)
- [Layout](#layout)
- [License](#license)

---

## Install

**Requirements:** macOS, FilmCraft 0.21 or later, Python 3.9 or later (standard library only), and
`ffmpeg` plus `ffprobe` for frames, review and looks. There is nothing to `pip install`.

```bash
brew install ffmpeg                       # if you don't have it
git clone https://github.com/remybroun/filmcraft-mcp.git ~/filmcraft-mcp
claude mcp add filmcraft -s user -- python3 -I ~/filmcraft-mcp/server.py
```

Any other MCP client: run `python3 -I /path/to/server.py` as a stdio server.

### Settings

All optional, as environment variables:

| Variable | Default |
| --- | --- |
| `FILMCRAFT_APP` | `/Applications/FilmCraft.app/Contents/MacOS/FilmCraft` |
| `FILMCRAFT_CONTROL_PORT` | `47321` |
| `FILMCRAFT_PROJECTS` | `~/Movies/FilmCraft` (where new projects go) |

### Verify the install

```bash
claude mcp list                           # filmcraft should show as connected
```

Then ask Claude to "open FilmCraft on a new project". It calls `filmcraft_launch`, and FilmCraft opens
under control.

---

## Quick start

Ask in plain words. For example:

> Put the three clips from ~/Downloads into a 9:16 story, 4 seconds each with cross dissolves,
> a "GOLDEN HOUR" title over the first one, a warm film look, and export it.

Claude opens FilmCraft on a new project, imports the clips, builds the edit in one batch, applies the
look, exports to `.mp4`, and can check the file with `filmcraft_review` (frames, loudness, silences).

---

## How it works

FilmCraft has two ways in, and the server uses both:

```
               ┌────────────────────────────┐
  MCP client ─►│ filmcraft-mcp (stdio)      │
               │                            │
               │  1. project engine ────────┼─► .fcproj JSON ─► reopen FilmCraft
               │  2. UI control ────────────┼─► localhost control port (--control)
               └────────────────────────────┘
```

1. **Project engine.** A FilmCraft project is a JSON `.fcproj` file. Edits save the open project,
   change the JSON (clips, effects, titles, transitions, audio, LUTs) and reopen FilmCraft on it. This
   is reliable and fast, and it is how almost all editing is done.
2. **UI control.** FilmCraft started with `--control PORT` runs a localhost JSON-lines control server:
   screenshots, the list of UI elements, clicks, keys and typing. The server uses it to look at the
   Program monitor, move the playhead, save and export, and exposes it for anything else.

### Security

The server starts FilmCraft itself, with a random token kept in
`~/Library/Application Support/filmcraft-mcp/token` (mode 600). The server talks to it on 127.0.0.1,
and FilmCraft drops any connection that doesn't carry the token. A FilmCraft that you opened normally can't be
controlled: quit it and let `filmcraft_launch` reopen it.

---

## Tools

| Tool | What it does |
| --- | --- |
| `filmcraft_launch` | Open FilmCraft under control on a project (created if missing), importing media files |
| `filmcraft_timeline` | Read the project: media, sequences, every clip with times, effects, transitions, titles |
| `filmcraft_edit` | Change the edit with a batch of operations (see [Edit operations](#edit-operations)) |
| `filmcraft_import` | Import media into the open project |
| `filmcraft_effects` | Search the effects and transitions catalog, with every parameter and default |
| `filmcraft_look` | Design colour looks: write `.cube` LUTs from simple recipes and preview them on frames |
| `filmcraft_frames` | Contact sheet of Program monitor frames at given times |
| `filmcraft_goto` | Move the playhead (seconds or timecode) |
| `filmcraft_export` | Export the sequence to H.264 `.mp4` with FilmCraft's exporter |
| `filmcraft_review` | Check a rendered file: frames, loudness (LUFS, true peak), silences |
| `filmcraft_save_as` | Save the project to a new file |
| `filmcraft_state` | Playhead, selection, open dialog, focus, project path |
| `filmcraft_quit` | Save and close FilmCraft |

**Direct UI control:** `filmcraft_screenshot`, `filmcraft_elements`, `filmcraft_click`,
`filmcraft_drag`, `filmcraft_hover`, `filmcraft_scroll`, `filmcraft_key`, `filmcraft_type`,
`filmcraft_call`.

---

## Edit operations

`filmcraft_edit` takes a list of operations, applied in order and saved as one change:

| Operations | For |
| --- | --- |
| `append`, `place`, `delete`, `move`, `trim`, `split`, `speed` | clips on the timeline |
| `add_effect`, `set_params` (with keyframes), `remove_effect` | effects |
| `transition`, `remove_transition`, `fade` | transitions and fades |
| `title` | text on screen |
| `volume`, `track` | audio levels, mute, solo, lock |
| `frame` | fill or fit clips to the frame (for example 16:9 into 9:16) |
| `look` | apply a `.cube` LUT through FilmCraft's Lumetri effect |
| `create_sequence`, `rename` | sequences |

The full syntax is in the tool's description, which MCP clients show to the model.

---

## Looks

`filmcraft_look` writes 33-point `.cube` LUTs from recipes and returns a before/after grid on frames of
your footage.

- **Recipe controls:** exposure, white balance, contrast, CDL, hue shifts, split toning, skin
  protection and fade.
- **Portable:** the LUTs work in FilmCraft (the `look` op) and in DaVinci Resolve, Premiere Pro and
  Final Cut Pro.
- **Embedded in the project:** FilmCraft only uses LUTs stored inside the project, so the `look` op
  embeds the `.cube` in the project's LUT library and points the clip's Lumetri `look_lut` at it.
- **iPhone HDR (HLG):** FilmCraft tone maps it to Rec.709 itself, a little brighter than ffmpeg's
  tone mapping. For looks that match exactly, design them on a neutral FilmCraft export of the footage.

---

## Limits

- Drag and drop from the bin or the Effects panel onto the timeline does not work through UI control;
  the project engine (`filmcraft_edit`) is used instead.
- Clicks can't hold modifier keys.
- The `.fcproj` format is FilmCraft's internal format (schema 19 in 0.21.1) and may change between
  versions.

---

## Layout

```
server.py              MCP server (stdio, JSON-RPC) and UI control client
project.py             reads and edits .fcproj projects
looks.py               LUT generator and before/after grids
effects_catalog.json   FilmCraft's effects and transitions with their parameters
templates.json         empty project template
assets/                images for this README
```

---

## License

MIT, see [LICENSE](./LICENSE).

FilmCraft is a separate project, licensed under MIT or Apache-2.0 by its authors. The effects catalog
describes its built-in effects, and the logo above is FilmCraft's app icon, used only to show what
this server works with. This project is not made by, endorsed by, or affiliated with the FilmCraft /
ArtCraft team.
