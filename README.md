# filmcraft-mcp

An [MCP](https://modelcontextprotocol.io) server that lets Claude (or any MCP client) edit video in
[FilmCraft](https://github.com/storytold/filmcraft), the open source desktop video editor: build a timeline from
your clips, cut and trim, add effects, transitions, titles and fades, mix audio, grade with LUT looks,
export, and check the result.

> Unofficial. This project is not made by or affiliated with the FilmCraft / ArtCraft team.

- macOS, FilmCraft 0.21 or later (tested with 0.21.1)
- Python 3.9+, standard library only
- `ffmpeg` and `ffprobe` for frames, review and looks (`brew install ffmpeg`)

## Install

```sh
git clone https://github.com/remybroun/filmcraft-mcp.git ~/filmcraft-mcp
claude mcp add filmcraft -s user -- python3 -I ~/filmcraft-mcp/server.py
```

Any other MCP client: run `python3 -I /path/to/server.py` as a stdio server.

Settings (environment variables, all optional):

| Variable | Default |
|---|---|
| `FILMCRAFT_APP` | `/Applications/FilmCraft.app/Contents/MacOS/FilmCraft` |
| `FILMCRAFT_CONTROL_PORT` | `47321` |
| `FILMCRAFT_PROJECTS` | `~/Movies/FilmCraft` (where new projects go) |

## How it works

FilmCraft has two ways in, and the server uses both:

1. **Project engine.** A FilmCraft project is a JSON `.fcproj` file. Edits save the open project, change the
   JSON (clips, effects, titles, transitions, audio, LUTs) and reopen FilmCraft on it. This is reliable and
   fast, and it is how almost all editing is done.
2. **UI control.** FilmCraft started with `--control PORT` runs a localhost JSON-lines control server:
   screenshots, the list of UI elements, clicks, keys and typing. The server uses it to look at the
   Program monitor, move the playhead, save and export, and exposes it for anything else.

The server starts FilmCraft itself, with a random token kept in
`~/Library/Application Support/filmcraft-mcp/token` (mode 600). A FilmCraft that you opened normally can't
be controlled: quit it and let `filmcraft_launch` reopen it.

## Tools

| Tool | What it does |
|---|---|
| `filmcraft_launch` | Open FilmCraft under control on a project (created if missing), importing media files |
| `filmcraft_timeline` | Read the project: media, sequences, every clip with times, effects, transitions, titles |
| `filmcraft_edit` | Change the edit with a batch of operations (below) |
| `filmcraft_import` | Import media into the open project |
| `filmcraft_effects` | Search the effects and transitions catalog, with every parameter and default |
| `filmcraft_look` | Design colour looks: write `.cube` LUTs from simple recipes and preview them on frames |
| `filmcraft_frames` | Contact sheet of Program monitor frames at given times |
| `filmcraft_goto` | Move the playhead (seconds or timecode) |
| `filmcraft_export` | Export the sequence to H.264 `.mp4` with FilmCraft's exporter |
| `filmcraft_review` | Check a rendered file: frames, loudness (LUFS, true peak), silences |
| `filmcraft_save_as` | Save the project to a new file |
| `filmcraft_state` | Playhead, selection, open dialog, focus, project path |
| `filmcraft_screenshot`, `filmcraft_elements`, `filmcraft_click`, `filmcraft_drag`, `filmcraft_hover`, `filmcraft_scroll`, `filmcraft_key`, `filmcraft_type`, `filmcraft_call` | Direct UI control |
| `filmcraft_quit` | Save and close FilmCraft |

### Edit operations

`filmcraft_edit` takes a list of operations, applied in order and saved as one change:

```
append, place, delete, move, trim, split, speed           clips on the timeline
add_effect, set_params (with keyframes), remove_effect    effects
transition, remove_transition, fade                       transitions and fades
title                                                     text on screen
volume, track                                             audio levels, mute, solo, lock
frame                                                     fill or fit clips to the frame (e.g. 16:9 into 9:16)
look                                                      apply a .cube LUT through FilmCraft's Lumetri effect
create_sequence, rename                                   sequences
```

The full syntax is in the tool's description, which MCP clients show to the model.

### Looks

`filmcraft_look` writes 33-point `.cube` LUTs from recipes (exposure, white balance, contrast, CDL, hue
shifts, split toning, skin protection, fade) and returns a before/after grid on frames of your footage.
The LUTs work in FilmCraft (`look` op) and in DaVinci Resolve, Premiere Pro and Final Cut Pro.

FilmCraft only uses LUTs stored inside the project, so the `look` op embeds the `.cube` in the project's
LUT library and points the clip's Lumetri `look_lut` at it.

iPhone HDR (HLG) footage: FilmCraft tone maps it to Rec.709 itself, a little brighter than ffmpeg's
tone mapping. For looks that match exactly, design them on a neutral FilmCraft export of the footage.

## Example

> Put the three clips from ~/Downloads into a 9:16 story, 4 seconds each with cross dissolves,
> a "GOLDEN HOUR" title over the first one, a warm film look, and export it.

## Limits

- Drag and drop from the bin or the Effects panel onto the timeline does not work through UI control;
  the project engine (`filmcraft_edit`) is used instead.
- Clicks can't hold modifier keys.
- The `.fcproj` format is FilmCraft's internal format (schema 19 in 0.21.1) and may change between versions.

## Files

- `server.py` MCP server (stdio, JSON-RPC) and UI control client
- `project.py` reads and edits `.fcproj` projects
- `looks.py` LUT generator and before/after grids
- `effects_catalog.json` FilmCraft's effects and transitions with their parameters
- `templates.json` empty project template

## License

MIT, see [LICENSE](LICENSE). FilmCraft is a separate project, licensed under MIT or Apache-2.0 by its
authors; the effects catalog describes its built-in effects.
