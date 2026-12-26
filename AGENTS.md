# Notes for agents working in this repo

A collection of Jim's personal automation scripts. The active part is `dnp` ("download and print"):
OnShape -> STL -> OrcaSlicer -> 3D printer. The rest is older and mostly independent (see the end).

## The dnp pipeline

| Step | File |
|---|---|
| Settings words, printer choice, glue | `dnp.sh` (`~/bin/dnp` is a symlink to it) |
| Download the STL from OnShape | `onshape.py`, driving Firefox through `AutoWebDriver.py` |
| Slice with OrcaSlicer, send to the printer, cancel, plate-clear | `slice.py`, with OrcaSlicer 2.5.3 in `tools/orca/` (not in git) |

Printer, preset, slicing and upload changes belong in slice.py. Before touching those, read "Printer findings" below,
README.md and the slice.py docstring (how the Orca command line has to be driven).

`~/src/build123d-investigation` (build123d CAD models) is a separate project whose Makefile calls `slice.py` here, so
keep its options compatible. slice.py and `tools/orca` lived there until 2026-12-18; their earlier history is in that repo.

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
- It has the stock 0.4 brass nozzle. A diamond nozzle is on order (2026-12-26), maybe a 0.6. `_nozzle6` /
  `slice.py --nozzle 0.6` switches machine, process and filament presets together to Orca's AD5X 0.6 ones
  (layers 0.18, 0.30 default, 0.42). Sliced only, not printed. Once the 0.6 is fitted, set `NOZZLE=0.6` in dnp.sh.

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

`onshapeAPI.py` / `onshapeAPI.sh` export by Part Studio name through OnShape's REST API,
without a browser. They follow the same last-line contract, with keys in `~/.config/onshape-api`. dnp.sh doesn't use them.

## Working safely

- **`dnp` and `slice.py --upload --print` move a real printer.** Only run them when Jim asks for that print.
- Slicing without `--upload` is always safe: `slice.py foo.stl --outdir <temp dir>`.
- `slice.py` also takes `.3mf` models (see README.md). `dnp.sh` still only handles OnShape's STLs.
- To test dnp.sh without downloading or printing, use a copy in a temp dir:
  1. Copy dnp.sh, replacing the final `"$SCRIPT_DIR/slice.py"` with `echo WOULD RUN slice.py`.
     Check that the replacement worked before running it.
  2. Next to it, put a fake `onshape.py` that prints the name of a non-empty STL file in that directory.
  3. Put a fake `octoprint-cli` first on `PATH`; otherwise an Ender run heats the real printer.
  4. Run it with different names and `-words`, and compare the printed slice.py arguments.
- To test slice.py's AD5X code, run a small local HTTP server as the printer and point `FLASHFORGE_CONFIG` at a test
  config with `ip = 127.0.0.1` (port 8898).
- Logins, the printer's serial and its check code live in `~/.config`. Keep them out of this repo, which has a GitHub remote.

## State on 2026-12-23

- Work is on `main`, pushed to GitHub. `onshape-headless` was merged into it and is no longer needed.
- Auto-orient is off by default (`ORIENT=()` in dnp.sh); `_orient` / `-orient` turns it on, `_noorient` off.
- `_walls<N>` (1-20) sets `wall_loops`; Jim prints functional parts and cares most about speed and strength.

## Printer findings and untested areas

- **Filaments other than PLA are untested on real prints, on either printer.** Set aside for now;
  PLA is the only material in use. Known so far:
  - Ender-3 V2, PETG: `~/src/build123d-investigation/ref/v36 rack and pinion.stl` at `--layer .12` fails with "Found G-code in
    unprintable area" (also before the multi-printer change). Likely the PETG profile's `auto_brim`
    pushing the 192 mm part past the 220 mm bed; slices fine with `brim_type` set explicitly, as
    dnp.sh does.
  - AD5X: the bed type defaults to "Textured PEI Plate" because the machine default ("Cool Plate")
    rejects PETG. Not checked against the plate that actually ships with the printer.
  - TPU and ABS presets slice, but temperatures/retraction are unreviewed.
  - AD5X, PP (`_pp`) and PP-GF (`_ppgf`): Orca's `Generic PP @System` / `Generic PP-GF @System` (no Flashforge
    presets), unchanged. Jim uses packing tape on the bed for PP. AD5X only: dnp.sh refuses them for the Ender.
    The AD5X has a stock brass nozzle, so Jim isn't printing fibre-filled filament (PP-GF, PLA-CF, PETG-CF) for now.
- **AD5X sending works** (first real print 2026-12-18, firmware 3.1.6). `flashforge()` in slice.py uses the
  stock firmware's LAN API (port 8898, only open in LAN-only mode), following the community docs at
  https://gitlab.com/parallel-7/flashforge-api-docs. Login is in `~/.config/flashforge-ad5x`.
  - Upload a sliced `.3mf`, not plain `.gcode`: with `.gcode` the printer recorded no filament info, ignored
    the IFS slot mapping and switched to slot 2 just before the first layer. Slot/colour come from the config,
    or from `--slot N`, which reads the slot's colour/material from the printer (slots 1 and 2 both printed).
  - Filenames with spaces, bed levelling and remote cancel all work.
  - After a finished or cancelled print the printer answers "busy" until the plate is confirmed clear
    (`--plate-clear`, which also closes the "Print Done" dialog, or its touchscreen). Never send that
    automatically: it would allow printing onto an old part.
  - Not tested on hardware: the external spool (`matl_station = false`), materials other than PLA, and the
    `--cancel` option itself (the same command sent by hand worked; the option was tested on a fake server).
  - dnp.sh deliberately has no word for `--plate-clear` (Jim runs slice.py by hand for that); it has none for
    `--cancel` either. `_slot1`-`_slot4` pick the slot.

## Other scripts

Not touched in the dnp work; described from a quick look only.

- `printStl.sh`: the old Cura-based version of dnp, still called by `pasteMask.sh` (KiCad board -> solder paste mask).
  `curaslice.sh` is a symlink to a file that no longer exists here, so this path is probably broken.
  `curaLogParser.py` and `stl_center` belong to it.
- `bshifter.py`, `BShifter.js`, `eso.py`, `fire3211.py`, `fireAssign.py`: web form and shift automation. `TODO` is about these.
- `preplyVocabScrape.py`: scrapes vocabulary from preply.com.
- `install.sh`: old dependency notes.
