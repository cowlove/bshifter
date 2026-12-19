# Notes for agents working in this repo

A collection of Jim's personal automation scripts. The active part is `dnp` ("download and print"):
OnShape -> STL -> OrcaSlicer -> 3D printer. The rest is older and mostly independent (see the end).

## The dnp pipeline spans two repos

| Step | File |
|---|---|
| Settings words, printer choice, glue | `dnp.sh` here (`~/bin/dnp` is a symlink to it) |
| Download the STL from OnShape | `onshape.py` here, driving Firefox through `AutoWebDriver.py` |
| Slice with OrcaSlicer, send to the printer, cancel, plate-clear | `~/src/build123d-investigation/scripts/slice.py` |

**Printer, preset, slicing and upload changes belong in slice.py, in the other repo.** Before touching those, read
`~/src/build123d-investigation/AGENTS.md` (printer API findings, untested areas), its README and the slice.py
docstring (how the Orca command line has to be driven). That repo is otherwise a separate project (build123d CAD models).

`dnp` downloads the left-most Part Studio of the most recently opened OnShape document to
`~/Downloads/N#### <name>.stl`, slices it into `~/Downloads/gcode/`, and **starts the print**.

## Printers

| dnp word | slice.py `--printer` | Sent through |
|---|---|---|
| `_printer1` (default) | `ad5x` (also slice.py's default): Flashforge AD5X, stock firmware | LAN API; login in `~/.config/flashforge-ad5x` |
| `_printer2` | `ender3v2`: Creality Ender-3 V2, UBL firmware | `octoprint-cli`; `~/.config/octoprint-cli.ini` |

The numbers were swapped on 2026-12-18 (the Ender used to be printer1), so older commits and tab names mean the opposite.

AD5X:
- The whole path works: several dnp prints completed from slot 2 on 2026-12-18.
- Stock Orca presets, unchanged. Jim wants Orca's own temperatures here unless one is given explicitly.
- Filament comes from the 4-slot IFS. `_slotN` picks the slot, else `slot` in the config file. An empty slot stops the run.
- After every finished or cancelled print it refuses jobs until the plate is confirmed clear, on its touchscreen or
  with `slice.py --plate-clear`. Jim deliberately keeps that out of dnp and runs it by hand. Never automate it: it
  would allow printing onto an old part.
- `slice.py --cancel` cancels the current print.
- Allow about 7-8 minutes of levelling and heating before the first layer.
- Tuned layer presets exist for 0.16, 0.20 and 0.24 mm; other heights use the 0.20 preset with only the height changed.

Ender:
- slice.py sets PLA to 200 C (stock is 220) and loads the UBL mesh after homing.
- dnp.sh preheats through OctoPrint before slicing.
- Silk PLA had bad layer adhesion here, hence `_silk` (225 C, less fan, slower, 4 walls, looser supports). On the
  AD5X `_silk` is the same as `_pla`.

PLA is the only material tested on real prints.

## Settings words (dnp.sh)

- Words come from the Part Studio name (`_word`) and then the command line (`-word`), which wins. `dnp --help` lists them.
- Order of precedence: command line, name, defaults at the top of dnp.sh, slice.py's printer defaults, Orca preset.
- An unknown `_word` in the name is ignored with a loud warning and **the print still goes ahead**. An unknown
  `-word` stops before anything runs.
- A slot word on the Ender is ignored with a message; it doesn't switch printers.
- `%` can't be used in names (OnShape turns it into `_`), hence `_infill30`.
- When adding a word, update together: the default and its comment at the top, `apply_word()`, `usage()`, and the
  slice.py arguments it maps to.

## onshape.py

- Contract with dnp.sh: the **last line of stdout** is the downloaded file's path. Other messages belong on stderr
  (AutoWebDriver prints debug to stdout, which is why only the last line counts). On failure dnp.sh must stop, never
  fall back to the newest older download.
- Headless by default; `./onshape.py --show` opens a visible browser for debugging.
- Login: `~/.config/onshape-login` (email on line 1, password on line 2).
- AutoWebDriver leaves Firefox running and reconnects to it on the next run, using the session recorded in
  `/tmp/selenium.onshape.py.headless` (no `.headless` with `--show`).
- It depends on OnShape's page structure (XPaths), so a hang or timeout often means their page changed.
- Uses the snap Firefox and geckodriver, and `stl_bbox` (from stl_cmd) to tell when the download is complete.
- Read tab names with `textContent`, not `.text`, which collapses repeated spaces and made the lookup hang.

`onshapeAPI.py` / `onshapeAPI.sh` (not in git as of 2026-12-18) export by Part Studio name through OnShape's REST API,
without a browser. They follow the same last-line contract, with keys in `~/.config/onshape-api`. dnp.sh doesn't use them.

## Working safely

- **`dnp` and `slice.py --upload --print` move a real printer.** Only run them when Jim asks for that print.
- Slicing without `--upload` is always safe: `slice.py foo.stl --outdir <temp dir>`.
- To test dnp.sh without downloading or printing, use a copy in a temp dir:
  1. Copy dnp.sh, replacing the final `~/src/build123d-investigation/scripts/slice.py` with `echo WOULD RUN slice.py`.
     Check that the replacement worked before running it.
  2. Next to it, put a fake `onshape.py` that prints the name of a non-empty STL file in that directory.
  3. Put a fake `octoprint-cli` first on `PATH`; otherwise an Ender run heats the real printer.
  4. Run it with different names and `-words`, and compare the printed slice.py arguments.
- To test slice.py's AD5X code, run a small local HTTP server as the printer and point `FLASHFORGE_CONFIG` at a test
  config with `ip = 127.0.0.1` (port 8898).
- Logins, the printer's serial and its check code live in `~/.config`. Keep them out of this repo, which has a GitHub remote.

## State on 2026-12-18

- Work is on branch `onshape-headless`, which isn't on the remote. The main branch is `main`.
- Auto-orient is off (`ORIENT=()` in dnp.sh), but `dnp --help` still says "Always: Orca auto-orients the part".

## Other scripts

Not touched in the dnp work; described from a quick look only.

- `printStl.sh`: the old Cura-based version of dnp, still called by `pasteMask.sh` (KiCad board -> solder paste mask).
  `curaslice.sh` is a symlink to a file that no longer exists here, so this path is probably broken.
  `curaLogParser.py` and `stl_center` belong to it.
- `bshifter.py`, `BShifter.js`, `eso.py`, `fire3211.py`, `fireAssign.py`: web form and shift automation. `TODO` is about these.
- `preplyVocabScrape.py`: scrapes vocabulary from preply.com.
- `install.sh`: old dependency notes.
