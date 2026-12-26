# bshifter

Personal automation scripts. The active part is `dnp`: download a part from OnShape, slice it and print it.

```
dnp.sh --onshape.py--> ~/Downloads/N#### <name>.stl --slice.py (OrcaSlicer)--> ~/Downloads/gcode/ --> printer
```

`dnp --help` lists the settings words. See AGENTS.md for how the parts fit together and what each printer needs.

## Slicing (OrcaSlicer CLI)
`./slice.py foo.stl` writes `gcode/foo.gcode` and `foo.statistics.json` next to the STL (`--outdir` to change),
plus a sliced `foo.3mf` for the AD5X. Add `--upload` to send it, and `--upload --print` to **start the print**.
It only needs the system Python. `~/src/build123d-investigation`'s Makefile uses it too.

* Defaults are the Flashforge AD5X's stock presets, unchanged: `Flashforge AD5X 0.4 nozzle`,
  `0.20mm Standard @FF AD5X` and `Flashforge PLA Basic @FF AD5X`. Run `./slice.py --list` for the other names.
* `--printer ender3v2` uses `Creality Ender-3 V2 0.4 nozzle`, `0.20mm Standard @Creality Ender3V2` and
  `CR-PLA @Ender-3 V2-all`, on the High Temp Plate (60 °C bed), with two changes on top of the stock
  values (its `tweaks` in the `PRINTERS` table in `slice.py`):
  - any filament with "PLA" in its name prints at 200 °C (stock CR-PLA is 220 °C);
  - the start G-code gets `G29 L0` / `G29 A` right after `G28`, to load and activate the
    saved UBL mesh. The slice fails if the G-code doesn't have them in that place.
  Model `SLICE_SETTINGS` (from a build123d `report.json` next to the STL) and `--set` can still override either.
* OrcaSlicer 2.5.3 is extracted in `tools/orca/squashfs-root/` and uses its own data dir,
  `tools/orca/data/`, so `~/.config/OrcaSlicer` is left alone.
* Orca 2.5 ships its stock presets packed as binary `.opc` files. The CLI only applies a stock
  preset in two steps: a stub naming it goes into a 3MF, `--uptodate` resolves it, overrides are patched in, then it's sliced.
  The `slice.py` docstring has the details.
* An unknown preset name makes Orca silently fall back to defaults. `slice.py` therefore checks
  every name against the packed presets before slicing, and checks the G-code header afterwards.
* `--strict` is on, so slicer warnings such as "needs support" fail the run. Pass `--no-strict` to turn it off.
* `--machine/--process/--filament` also accept a full preset JSON exported from the GUI.
* Printers: `--printer ad5x` (default) or `--printer ender3v2`, with `--material pla|petg|tpu|abs` (and `pp`, `ppgf` on the AD5X);
  the `PRINTERS` table in `slice.py` holds each one's stock presets. `--upload` sends to OctoPrint (Ender) or the AD5X's
  LAN API (needs `~/.config/flashforge-ad5x` and LAN-only mode; see `flashforge()` in slice.py).
  On the AD5X, `--slot N` picks the IFS slot.
  `--nozzle 0.6` (AD5X only) uses Orca's AD5X 0.6 machine, process and filament presets together.
* Setting overrides: `--supports tree|normal|off`, `--temp 210` (nozzle °C), `--layer 0.12` (mm), `--set key=value` (repeatable), or the model's
  `SLICE_SETTINGS`. Unknown keys are rejected, and the G-code header is checked to confirm they applied.

## 3MF models
`./slice.py foo.3mf` works like an STL (`clean_3mf()` in slice.py):
* The file's saved printer, filament and print settings are ignored; ours are used. Settings the author put on
  single parts are kept, with a message.
* Cut-outs and modifiers from Orca/Bambu files are kept. PrusaSlicer files that have them are refused, because
  Orca would print them as solid plastic.
* Multi-colour models print in one colour.
* All parts are arranged together. If they don't fit on one plate it stops; pick one with `--plate N`.
* Already-sliced files (`.gcode.3mf`) are refused: they only suit the printer they were made for.

## OctoPrint (octoprint-cli, Ender only)
With `--printer ender3v2`, `--upload` runs `octoprint-cli connection connect` and `files upload <gcode>`;
`--print` adds `print select <name>` and `print start`.

Set `OCTOPRINT_CLI` to change the base command. `octoprint-cli` 3.3.2 is installed on a24 in `~/.local/share/venvs/octoprint-cli` (linked as `~/.local/bin/octoprint-cli`); it reads `~/.config/octoprint-cli.ini`.
