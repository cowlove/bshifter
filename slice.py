#!/usr/bin/env python3
"""Slice an STL or 3MF with the OrcaSlicer CLI using stock presets; optionally send it to the printer.

The Flashforge AD5X is the default; --printer ender3v2 slices for the Ender-3 V2 (via OctoPrint).

Usage:
  slice.py out/foo/foo.stl                  # -> out/foo/gcode/foo.gcode + foo.statistics.json
  slice.py out/foo/foo.stl --printer ender3v2 --filament "CR-PETG @Ender-3 V2-all"
  slice.py out/foo/foo.stl --supports tree  # or --set enable_support=1 --set support_type=tree(auto)
  slice.py foo.stl --supports tree --temp 210 --layer 0.12
  slice.py out/foo/foo.stl --upload         # send to the printer, do not start
  slice.py out/foo/foo.stl --upload --print # ...and start printing (moves the printer!)
  slice.py --list [--printer ender3v2]      # best-effort list of the printer's preset names
  slice.py foo.3mf                          # its shapes, with our presets (see clean_3mf)
  slice.py foo.stl --material petg
  slice.py foo.stl --slot 2 --upload --print   # feed from IFS slot 2
  slice.py --cancel                         # AD5X: cancel the current print (no model needed)
  slice.py --plate-clear                    # AD5X: plate is empty: let the printer accept the next job

How it works (OrcaSlicer 2.5.x):
  Stock presets ship packed in resources/profiles/*.opc (binary, not JSON). The CLI only loads
  them from <datadir>/system, and a preset file passed with --load-settings only picks up stock
  values if it is a stub naming the system preset ({"name": ..., "from": "system"}). Even then the
  values aren't applied until the project is re-resolved, and re-resolving (--uptodate) resets every
  preset key to stock, wiping any override. So:
    1. load stubs + STL, --export-3mf          (records preset names in the project)
    2. --uptodate --export-3mf resolved.3mf    (every value filled in from the stock presets)
    3. patch overrides into resolved.3mf's Metadata/project_settings.config
    4. --slice resolved.3mf, no --uptodate     (slices exactly what's in the project)
  Overrides come from --supports/--set and the model's SLICE_SETTINGS, and are checked against
  the G-code header afterwards. Verified 2026-12-10: stock values intact, supports applied.

Finding Orca: $ORCA_SLICER, tools/orca/squashfs-root/AppRun, tools/orca/*.AppImage, PATH, flatpak.
"""
import argparse
import glob
import json
import os
import re
import shlex
import shutil
import struct
import subprocess
import time
import zipfile
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATADIR = ROOT / "tools/orca/data"  # isolated Orca config dir (doesn't touch ~/.config/OrcaSlicer)
# The printers this script knows. --printer picks one; --machine/--process/--filament/--bed still override.
#   layers:    --layer heights that have a stock process preset (others change only layer_height on `process`)
#   materials: --material shortcuts -> stock filament presets
#   bed:       Orca bed type, or None to keep the machine's default
#   tweaks:    changes this particular printer needs on top of its stock profile (see printer_overrides)
#   upload:    how --upload sends the gcode ("octoprint", "flashforge" or None)
#   nozzles:   --nozzle sizes other than 0.4, each replacing machine/process/layers/materials
PRINTERS = {
    "ender3v2": dict(
        machine="Creality Ender-3 V2 0.4 nozzle",
        process="0.20mm Standard @Creality Ender3V2",
        layers={0.12: "0.12mm Fine @Creality Ender3V2", 0.15: "0.15mm Optimal @Creality Ender3V2",
                0.2: "0.20mm Standard @Creality Ender3V2", 0.24: "0.24mm Draft @Creality Ender3V2"},
        materials={"pla": "CR-PLA @Ender-3 V2-all", "petg": "CR-PETG @Ender-3 V2-all",
                   "tpu": "CR-TPU @Ender-3 V2-all", "abs": "Generic ABS @Ender-3 V2-all"},
        bed="High Temp Plate",  # PLA bed 60C; "Cool Plate" would give 35C
        tweaks={"pla_nozzle_temp": 200,  # stock CR-PLA is 220C
                "ubl_after_g28": True},  # UBL firmware: load + activate the saved mesh after homing
        upload="octoprint"),
    "ad5x": dict(  # stock Flashforge AD5X profile, no tweaks yet
        machine="Flashforge AD5X 0.4 nozzle",
        process="0.20mm Standard @FF AD5X",
        layers={0.16: "0.16mm Standard @FF AD5X", 0.2: "0.20mm Standard @FF AD5X",
                0.24: "0.24mm Draft @FF AD5X"},
        materials={"pla": "Flashforge PLA Basic @FF AD5X", "petg": "Flashforge HS PETG @FF AD5X",
                   "tpu": "Flashforge TPU 95A @FF AD5X", "abs": "Flashforge ABS Basic @FF AD5X",
                   "pp": "Generic PP @System", "ppgf": "Generic PP-GF @System"},  # no Flashforge PP presets; Orca's generic ones
        bed="Textured PEI Plate",  # assumed; the default "Cool Plate" rejects PETG
        nozzles={0.6: dict(  # all three presets have to match the nozzle, or line widths are wrong
            machine="Flashforge AD5X 0.6 nozzle",
            process="0.30mm Standard @FF AD5X 0.6 nozzle",
            layers={0.18: "0.18mm Fine @FF AD5X 0.6 nozzle", 0.3: "0.30mm Standard @FF AD5X 0.6 nozzle",
                    0.42: "0.42mm Draft @FF AD5X 0.6 nozzle"},
            materials={"pla": "Flashforge PLA Basic @FF AD5X 0.6 nozzle",
                       "petg": "Flashforge HS PETG @FF AD5X 0.6 nozzle",
                       "tpu": "Flashforge TPU 95A @FF AD5X 0.6 nozzle",
                       "abs": "Flashforge ABS Basic @FF AD5X 0.6 nozzle",
                       "pp": "Generic PP @System", "ppgf": "Generic PP-GF @System"})},
        tweaks={},
        upload="flashforge"),  # stock firmware LAN API, see flashforge() and ~/.config/flashforge-ad5x
}
DEFAULT_PRINTER = "ad5x"
UBL_AFTER_G28 = "G29 L0 ; Load mesh level\nG29 A  ; activate"
G28_LINE = re.compile(r"^G28\b.*$", re.M)


def printer_overrides(resolved: Path, filament: str, tweaks: dict) -> dict:
    """Per-printer tweaks, built on the resolved stock values."""
    with zipfile.ZipFile(resolved) as z:
        cfg = json.loads(z.read("Metadata/project_settings.config"))
    o = {}
    if tweaks.get("ubl_after_g28"):
        start = cfg["machine_start_gcode"]
        if "G29 A" not in start:
            if len(G28_LINE.findall(start)) != 1:
                raise SystemExit("stock start gcode has no single G28 line to put the UBL mesh load after")
            start = G28_LINE.sub(lambda m: m.group(0) + "\n" + UBL_AFTER_G28, start)
        o["machine_start_gcode"] = start
    if tweaks.get("pla_nozzle_temp") and "PLA" in filament.upper():
        t = [str(tweaks["pla_nozzle_temp"])] * len(cfg["nozzle_temperature"])
        o.update(nozzle_temperature=t, nozzle_temperature_initial_layer=t)
    return o
FLATPAK_ID = "com.orcaslicer.OrcaSlicer"


def find_orca():
    cands = [os.environ.get("ORCA_SLICER"), str(ROOT / "tools/orca/squashfs-root/AppRun")]
    cands += sorted(glob.glob(str(ROOT / "tools/orca/*.AppImage")))
    cands += [shutil.which(n) for n in ("orca-slicer", "OrcaSlicer", "orcaslicer")]
    for c in cands:
        if c and os.access(c, os.X_OK):
            return [c]
    if shutil.which("flatpak") and subprocess.run(["flatpak", "info", FLATPAK_ID], capture_output=True).returncode == 0:
        return ["flatpak", "run", "--command=orca-slicer", FLATPAK_ID]
    return None


def find_profiles_dir(orca):
    if os.environ.get("ORCA_RESOURCES"):
        return Path(os.environ["ORCA_RESOURCES"]) / "profiles"
    if orca and orca[0] != "flatpak":
        b = Path(orca[0]).resolve().parent
        for c in (b / "resources/profiles", b.parent / "resources/profiles", b / "squashfs-root/resources/profiles"):
            if c.is_dir():
                return c
    return None


def seed_datadir(profiles: Path):
    """Copy the packed stock presets into <datadir>/system once (what the GUI does on first run)."""
    sysdir = DATADIR / "system"
    sysdir.mkdir(parents=True, exist_ok=True)
    for opc in profiles.glob("*.opc"):
        dst = sysdir / opc.name
        if not dst.exists() or dst.stat().st_size != opc.stat().st_size:
            shutil.copy2(opc, dst)


def preset_exists(profiles: Path, name: str) -> bool:
    """Orca silently falls back to defaults for an unknown preset name, so check first.
    Names are stored in the .opc string tables as <u64 little-endian length><utf-8 bytes>."""
    key = struct.pack("<Q", len(name.encode())) + name.encode()
    return any(key in opc.read_bytes() for opc in profiles.glob("*.opc"))


def stub(kind, name_or_path, extra=None):
    p = Path(name_or_path)
    if p.suffix == ".json" and p.exists():
        d = json.loads(p.read_text())  # a full preset exported from the GUI
    else:
        d = {"type": kind, "name": name_or_path, "from": "system"}
    d.update(extra or {})
    return d


def run(cmd, log: Path):
    env = dict(os.environ, APPIMAGE_EXTRACT_AND_RUN="1")
    with log.open("w") as f:
        r = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, env=env, cwd=log.parent)  # Orca drops 00000.log in cwd
    return r.returncode


def result_error(outdir: Path):
    try:
        r = json.loads((outdir / "result.json").read_text())
        return f"{r.get('error_string')} (return_code {r.get('return_code')}); warnings: {r.get('warnings')}"
    except Exception:
        return "(no result.json)"


LIST_MATCH = {"ender3v2": ("Creality.opc", r"Ender-?3 ?V2(?! ?Neo)"),
              "ad5x": ("Flashforge.opc", r"AD5X(?! 0\.(25|6|8) nozzle)")}  # 0.4 nozzle presets only


def list_presets(profiles: Path, printer: str):
    """Best effort: pull preset-looking names for `printer` out of the packed .opc string tables,
    keeping only exact preset names (a stray length byte can land on the end of a string)."""
    opc, pat = LIST_MATCH[printer]
    names = set()
    for m in re.finditer(rb"[\x20-\x7e]{8,}", (profiles / opc).read_bytes()):
        s = m.group().decode()
        for c in (s, s[:-1]):
            if re.search(pat, c) and "/" not in c and not re.search(r"\.(stl|svg|png|json)", c) \
                    and preset_exists(profiles, c):
                names.add(c)
    for n in sorted(names):
        print(" ", n)
    print("(generic library filaments also work, e.g. 'Generic PETG @System')")


def clean_3mf(src: Path, dst: Path):
    """Copy a 3MF model without the printer/print settings and slicer identity it was saved with, so it slices
    with our presets just like an STL. Otherwise Orca resets our overrides to stock for a project file, and
    refuses files saved by a newer slicer. Part types (cut-outs, modifiers) and per-object settings are kept."""
    keep = ("Metadata/model_settings.config", "Metadata/Slic3r_PE_model.config")
    try:
        zin = zipfile.ZipFile(src)
    except zipfile.BadZipFile:
        raise SystemExit(f"{src.name} is not a valid 3MF file")
    meshes = colours = False
    settings = ""
    with zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            name = item.filename.lstrip("/")
            if name.startswith("Metadata/") and name not in keep:
                continue
            data = zin.read(item)
            if name.endswith(".model"):
                meshes |= re.search(rb"<(\w+:)?triangle\s", data) is not None
                colours |= b"paint_color=" in data or b"mmu_segmentation=" in data
                head, sep, rest = data.partition(b"<resources")
                data = re.sub(rb"<metadata\b[^>]*?(/>|>.*?</metadata>)", b"", head, flags=re.S) + sep + rest
            elif name in keep:
                settings += data.decode(errors="replace")
            zout.writestr(name, data)
    if not meshes:
        raise SystemExit(f"{src.name} has no model in it, probably because it's already sliced (G-code only, for one "
                         "particular printer). Use the original model instead.")
    # PrusaSlicer's cut-outs/modifiers/support blockers: Orca would import them as solid parts
    if re.search(r'key="volume_type" value="(?!ModelPart")|key="modifier" value="1"', settings):
        raise SystemExit(f"{src.name} has PrusaSlicer cut-outs or modifiers, which would print as solid plastic. "
                         "Open it in PrusaSlicer and export an STL instead.")
    pairs = re.findall(r'key="([^"]+)" value="([^"]*)"', settings)
    if colours or any(k == "extruder" and v not in ("", "0", "1") for k, v in pairs):
        print("3mf: made for several colours; printing it all in one")
    own = sorted({f"{k}={v}" for k, v in pairs if k in OBJECT_SETTINGS or k.startswith("support_")})
    if own:
        print(f"3mf: the file's own settings for some parts win over ours: {', '.join(own)}")


OBJECT_SETTINGS = {"layer_height", "wall_loops", "enable_support", "sparse_infill_density", "sparse_infill_pattern",
                   "top_shell_layers", "bottom_shell_layers", "brim_type", "outer_wall_speed", "inner_wall_speed"}


def patch_project(src: Path, dst: Path, overrides: dict):
    """Copy a 3MF, applying `overrides` to its project settings (what the slice actually uses)."""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "Metadata/project_settings.config":
                cfg = json.loads(data)
                unknown = [k for k in overrides if k not in cfg]
                if unknown:
                    raise SystemExit(f"unknown Orca setting(s): {unknown}")
                cfg.update(overrides)
                data = json.dumps(cfg, indent=4).encode()
            zout.writestr(item, data)


SUPPORTS = {"off": {"enable_support": "0"},
            "tree": {"enable_support": "1", "support_type": "tree(auto)"},
            "normal": {"enable_support": "1", "support_type": "normal(auto)"}}


FLASHFORGE_CONFIG = Path.home() / ".config/flashforge-ad5x"
FLASHFORGE_CONFIG_HELP = f"""{FLASHFORGE_CONFIG} should contain (chmod 600):
    ip = 192.168.x.y        # the printer's address
    serial = SN...          # Settings > About / Device Info on the printer
    checkcode = 3f9a0c1e    # 8 characters, on the network screen next to the LAN-only switch
  optional:
    leveling = true         # level the bed before each print
    matl_station = false    # true: feed from the IFS material station (one tool -> one slot)
    slot = 1                # IFS slot 1-4 when matl_station = true
    material = PLA          # name/colour shown on the printer for that slot
    color = #FFFFFF
  and LAN-only mode must be switched on on the printer."""


def flashforge_config() -> dict:
    try:
        lines = FLASHFORGE_CONFIG.read_text().splitlines()
    except OSError:
        raise SystemExit(f"--upload: no {FLASHFORGE_CONFIG}\n{FLASHFORGE_CONFIG_HELP}")
    cfg = {"leveling": "true", "matl_station": "false", "slot": "1", "material": "PLA", "color": "#FFFFFF"}
    for ln in lines:
        ln = re.sub(r"\s+#\s.*$", "", ln)  # "  # comment" (but not "#FFFFFF")
        k, sep, v = ln.partition("=")
        if sep and not k.lstrip().startswith("#"):
            cfg[k.strip().lower()] = v.strip()
    missing = [k for k in ("ip", "serial", "checkcode") if not cfg.get(k)]
    if missing:
        raise SystemExit(f"--upload: {FLASHFORGE_CONFIG} is missing {missing}\n{FLASHFORGE_CONFIG_HELP}")
    return cfg


FLASHFORGE_IDLE = ("ready", "completed", "cancel")  # the last two wait for "plate is clear"
FLASHFORGE_CODES = {-1: "bad parameters", -2: "LAN-only mode is off (turn it on in the printer's network settings)",
                    1: "serial number or check code is wrong", 2: "printer is busy", 3: "file does not exist"}


def flashforge_post(cfg: dict, path: str, data: bytes, headers: dict) -> dict:
    import urllib.request
    req = urllib.request.Request(f"http://{cfg['ip']}:8898{path}", data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            reply = json.loads(r.read() or b"{}")
    except Exception as e:
        raise SystemExit(f"FLASHFORGE {path} FAILED: {e}")
    code = reply.get("code")
    if code != 0:
        why = FLASHFORGE_CODES.get(code, "")
        raise SystemExit(f"FLASHFORGE {path} FAILED: code {code} {reply.get('message')!r} {why}".rstrip())
    return reply


def flashforge_json(cfg: dict, path: str, **body) -> dict:
    body = {"serialNumber": cfg["serial"], "checkCode": cfg["checkcode"], **body}
    return flashforge_post(cfg, path, json.dumps(body).encode(), {"Content-Type": "application/json"})


def flashforge_status(cfg: dict) -> str:
    return flashforge_json(cfg, "/detail").get("detail", {}).get("status", "?")


def flashforge_wait(cfg: dict, want: tuple, what: str, timeout: float = 45):
    """Poll until the printer's status is one of `want`."""
    end = time.time() + timeout
    while (status := flashforge_status(cfg)) not in want:
        if time.time() > end:
            raise SystemExit(f"FLASHFORGE: {what} was accepted, but the printer is still {status!r}")
        time.sleep(2)
    print(f"  printer status: {status}")


def flashforge_use_slot(cfg: dict, slot: int) -> dict:
    """--slot: feed from this IFS slot instead of the config file's, with the colour/material set on the printer."""
    station = flashforge_json(cfg, "/detail").get("detail", {}).get("matlStationInfo") or {}
    info = next((i for i in station.get("slotInfos") or [] if i.get("slotId") == slot), None)
    if not info or not info.get("hasFilament"):
        raise SystemExit(f"--slot {slot}: the printer reports no filament in that slot (nothing sliced or uploaded)")
    cfg = {**cfg, "matl_station": "true", "slot": str(slot), "color": info.get("materialColor") or "#FFFFFF",
           "material": info.get("materialName") or cfg["material"]}
    print(f"IFS slot: {slot} ({cfg['material']} {cfg['color']})")
    return cfg


def flashforge_cancel(cfg: dict):
    """Cancel the current print. The printer then refuses new jobs until --plate-clear (or its touchscreen)."""
    status = flashforge_status(cfg)
    print(f"  printer status: {status}")
    if status in FLASHFORGE_IDLE:
        print("nothing to cancel")
        return
    print("cancelling the print")
    flashforge_json(cfg, "/control", payload={"cmd": "jobCtl_cmd", "args": {"jobID": "", "action": "cancel"}})
    flashforge_wait(cfg, FLASHFORGE_IDLE, "cancel")


def flashforge_plate_clear(cfg: dict):
    """Tell the printer the plate is empty, as its touchscreen asks after a finished or cancelled print."""
    status = flashforge_status(cfg)
    print(f"  printer status: {status}")
    if status == "ready":
        print("already ready, no need to confirm the plate is clear")
        return
    if status not in FLASHFORGE_IDLE:
        raise SystemExit(f"FLASHFORGE: printer is {status!r}, not confirming the plate is clear")
    print("confirming the plate is clear")
    flashforge_json(cfg, "/control", payload={"cmd": "stateCtrl_cmd", "args": {"action": "setClearPlatform"}})
    flashforge_wait(cfg, ("ready",), "plate clear")


def flashforge(gcode: Path, do_print: bool, cfg: dict):
    """Flashforge AD5X / Adventurer 5M stock firmware HTTP API on port 8898 (community docs:
    https://github.com/Parallel-7/flashforge-api-docs). POST /detail to check it's reachable and idle,
    then POST /uploadGcode (multipart, credentials in headers) with printNow = do_print.
    `gcode` is a sliced .3mf: with a plain .gcode the printer ignored the IFS slot mapping (it used slot 2)."""
    import base64
    import uuid
    base = f"http://{cfg['ip']}:8898"
    auth = {"serialNumber": cfg["serial"], "checkCode": cfg["checkcode"]}

    print(f"$ POST {base}/detail")
    status = flashforge_status(cfg)
    print(f"  printer status: {status}")
    if do_print and status in FLASHFORGE_IDLE and status != "ready":
        raise SystemExit(f"FLASHFORGE: last print is {status!r} and the plate hasn't been confirmed clear "
                         "(nothing uploaded).\n  Empty the plate, then add --plate-clear or confirm on the touchscreen.")
    if do_print and status != "ready":
        raise SystemExit(f"FLASHFORGE: printer is {status!r}, not starting a print (nothing uploaded)")

    data = gcode.read_bytes()
    boundary = uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"gcodeFile\"; filename=\"{gcode.name}\"\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
    headers = {**auth, "Content-Type": f"multipart/form-data; boundary={boundary}",
               "fileSize": str(len(data)), "printNow": "true" if do_print else "false",
               "levelingBeforePrint": cfg["leveling"].lower(), "flowCalibration": "false"}
    if cfg["matl_station"].lower() == "true":
        mapping = [{"toolId": 0, "slotId": int(cfg["slot"]), "materialName": cfg["material"],
                    "toolMaterialColor": cfg["color"], "slotMaterialColor": cfg["color"]}]
        headers.update(useMatlStation="true", gcodeToolCnt="1",
                       materialMappings=base64.b64encode(json.dumps(mapping).encode()).decode())
    else:
        headers.update(useMatlStation="false", gcodeToolCnt="0")
    print(f"$ POST {base}/uploadGcode  {gcode.name} ({len(data)} bytes), printNow={headers['printNow']}, "
          f"useMatlStation={headers['useMatlStation']}")
    flashforge_post(cfg, "/uploadGcode", body, headers)
    print("PRINT STARTED" if do_print else "UPLOADED (not started)")
    return 0


def octoprint(gcode: Path, do_print: bool):
    """Mirror the user's script: connection connect, files upload, [print select, print start]."""
    base = shlex.split(os.environ.get("OCTOPRINT_CLI", "octoprint-cli"))
    steps = [["connection", "connect"], ["files", "upload", gcode.name]]  # run in gcode dir: server name = basename
    if do_print:
        steps += [["print", "select", gcode.name], ["print", "start"]]
    for s in steps:
        cmd = base + s
        print("$", shlex.join(cmd))
        r = subprocess.run(cmd, cwd=gcode.parent)
        if r.returncode != 0:
            print(f"OCTOPRINT STEP FAILED: {shlex.join(cmd)} (exit {r.returncode})", file=sys.stderr)
            return 1
    print("PRINT STARTED" if do_print else "UPLOADED (not started)")
    return 0


def main():
    sys.stdout.reconfigure(line_buffering=True)  # keep progress lines in order with errors when piped
    ap = argparse.ArgumentParser()
    ap.add_argument("model", nargs="?", type=Path, help="an .stl or .3mf file")
    ap.add_argument("--plate", type=int, metavar="N", help="which plate to slice, when the parts don't fit on one")
    ap.add_argument("--printer", choices=PRINTERS, default=DEFAULT_PRINTER,
                    help=f"which printer's stock presets to use (default: {DEFAULT_PRINTER})")
    ap.add_argument("--material", help="filament shortcut for the printer, e.g. pla, petg, tpu, abs, pp, ppgf (AD5X) (default: pla)")
    ap.add_argument("--nozzle", type=float, default=0.4,
                    help="nozzle size, mm: picks the matching machine, process and filament presets "
                         "(default 0.4; ad5x also 0.6)")
    ap.add_argument("--machine", help="stock preset name or exported JSON (default: the printer's)")
    ap.add_argument("--process", help="stock preset name or exported JSON (default: the printer's 0.20mm)")
    ap.add_argument("--filament", help="stock preset name or exported JSON (overrides --material)")
    ap.add_argument("--bed", help="Orca bed type (picks the bed temp from the filament; default: the printer's)")
    ap.add_argument("--outdir", type=Path, help="default: <model dir>/gcode")
    ap.add_argument("--orient", action="store_true", help="let Orca auto-orient the part")
    ap.add_argument("--face-down", metavar="NX,NY,NZ",
                    help="lay the part on the face whose outward normal is this (model coords), "
                         "e.g. -1,0,0 = on its -X side; default: PRINT_FACE_NORMAL from the model")
    ap.add_argument("--supports", choices=SUPPORTS, help="shortcut for the support settings")
    ap.add_argument("--layer", type=float, metavar="MM",
                    help="layer height, 0.08-0.28 (0.6 nozzle: 0.42); uses the printer's matching stock preset if it has one (Ender: "
                         "0.12/0.15/0.20/0.24, AD5X: 0.16/0.20/0.24, AD5X 0.6: 0.18/0.30/0.42) unless --process is given, "
                         "otherwise changes only the height")
    ap.add_argument("--temp", type=int, metavar="C",
                    help="nozzle temperature, all layers (default: the filament preset's; Ender PLA 200)")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                    help="override any Orca setting (repeatable); default: SLICE_SETTINGS from the model")
    ap.add_argument("--no-strict", action="store_true", help="don't fail on slicer warnings (e.g. needs support)")
    ap.add_argument("--list", action="store_true", help="list the printer's preset names and exit")
    ap.add_argument("--upload", action="store_true", help="send to the printer (AD5X: LAN API, Ender: OctoPrint)")
    ap.add_argument("--slot", type=int, choices=(1, 2, 3, 4),
                    help="with --upload: IFS slot to print from (ad5x only; default: slot in ~/.config/flashforge-ad5x)")
    ap.add_argument("--cancel", action="store_true", help="cancel the printer's current print, no slicing (ad5x only)")
    ap.add_argument("--plate-clear", action="store_true",
                    help="tell the printer its plate is empty after a finished or cancelled print (ad5x only); "
                         "alone, with --cancel, or with --upload --print")
    ap.add_argument("--print", action="store_true", help="with --upload: also start the print")
    args = ap.parse_args()

    pr = PRINTERS[args.printer]
    if args.nozzle != 0.4:
        if args.nozzle not in pr.get("nozzles", {}):
            ap.error(f"--nozzle {args.nozzle:g}: {args.printer} has presets for 0.4"
                     + "".join(f", {n:g}" for n in pr.get("nozzles", {})))
        pr = {**pr, **pr["nozzles"][args.nozzle]}
    if args.slot and (pr["upload"] != "flashforge" or not args.upload):
        ap.error("--slot needs --printer ad5x and --upload")
    if args.cancel or args.plate_clear:
        if pr["upload"] != "flashforge":
            ap.error("--cancel and --plate-clear need --printer ad5x")
        if args.cancel and args.model:
            ap.error("--cancel doesn't take a model")
        if args.model and not args.print:
            ap.error("--plate-clear with a model needs --upload --print")
        if not args.model:
            cfg = flashforge_config()
            if args.cancel:
                flashforge_cancel(cfg)
            if args.plate_clear:
                flashforge_plate_clear(cfg)
            return 0

    orca = find_orca()
    if not orca:
        raise SystemExit("OrcaSlicer not found (see README) or set ORCA_SLICER=/path/to/orca")
    profiles = find_profiles_dir(orca)
    if not profiles:
        raise SystemExit("Orca resources/profiles not found; set ORCA_RESOURCES=/path/to/resources")
    if args.list:
        list_presets(profiles, args.printer)
        return 0
    if not args.model:
        ap.error("model is required")
    if args.temp is not None and not 170 <= args.temp <= 260:
        ap.error("--temp must be 170-260 (C)")
    max_layer = round(0.7 * args.nozzle, 2)  # 0.4 -> 0.28, 0.6 -> 0.42
    if args.layer is not None and not 0.08 <= args.layer <= max_layer:
        ap.error(f"--layer must be 0.08-{max_layer:g} (mm) for a {args.nozzle:g} nozzle")
    if args.material and args.material.lower() not in pr["materials"]:
        ap.error(f"--material for {args.printer}: one of {', '.join(pr['materials'])}")
    args.machine = args.machine or pr["machine"]
    args.process = args.process or pr["layers"].get(args.layer, pr["process"])
    args.filament = args.filament or pr["materials"][(args.material or "pla").lower()]
    args.bed = args.bed or pr["bed"]
    if args.upload and not pr["upload"]:
        ap.error(f"--upload: no upload method set up for {args.printer} yet")
    if args.upload and pr["upload"] == "flashforge":
        ff_cfg = flashforge_config()  # fail before slicing if the printer's login file is missing
        if args.slot:
            ff_cfg = flashforge_use_slot(ff_cfg, args.slot)
    if args.print and not args.upload:
        ap.error("--print requires --upload")
    for kind, name in (("machine", args.machine), ("process", args.process), ("filament", args.filament)):
        if not (Path(name).suffix == ".json" and Path(name).exists()) and not preset_exists(profiles, name):
            raise SystemExit(f"unknown {kind} preset {name!r} (Orca would silently use defaults); see --list")
    seed_datadir(profiles)

    model = args.model.resolve()
    if not model.is_file():
        ap.error(f"no such file: {args.model}")
    if args.plate is not None and args.plate < 1:
        ap.error("--plate starts at 1")
    # print orientation: --face-down wins, else PRINT_FACE_NORMAL recorded by render_check
    face_down = args.face_down
    report = model.parent / "report.json"
    if face_down is None and report.exists():
        n = json.loads(report.read_text()).get("print_face_normal")
        face_down = ",".join(f"{v:g}" for v in n) if n else None
    # setting overrides: model's SLICE_SETTINGS, then --supports/--layer/--temp, then --set (later wins)
    overrides = {"curr_bed_type": args.bed} if args.bed else {}
    if report.exists():
        overrides.update(json.loads(report.read_text()).get("slice_settings") or {})
    overrides.update(SUPPORTS.get(args.supports, {}))
    if args.layer is not None:
        overrides["layer_height"] = f"{args.layer:g}"
    if args.temp is not None:
        overrides.update(nozzle_temperature=[str(args.temp)], nozzle_temperature_initial_layer=[str(args.temp)])
    for kv in args.set:
        k, sep, v = kv.partition("=")
        if not sep:
            ap.error(f"--set needs KEY=VALUE, got {kv!r}")
        overrides[k] = v
    outdir = (args.outdir or args.model.parent / "gcode").resolve()
    if outdir / f"{model.stem}.3mf" == model:
        ap.error("--outdir is the model's own folder, so the sliced .3mf would overwrite it")
    work = outdir / "work"
    work.mkdir(parents=True, exist_ok=True)
    if model.suffix.lower() == ".3mf":
        clean_3mf(model, work / "model.3mf")
        model_in = work / "model.3mf"
    else:
        model_in = model
    for old in list(outdir.glob("plate_*")) + [outdir / "result.json"]:
        old.unlink(missing_ok=True)

    files = {
        "machine": stub("machine", args.machine),
        "process": stub("process", args.process),
        "filament": stub("filament", args.filament),
    }
    for k, d in files.items():
        (work / f"{k}.json").write_text(json.dumps(d, indent=2))
    print(f"printer:  {args.printer}\nmachine:  {args.machine}\nprocess:  {args.process}\n"
          f"filament: {args.filament}\nbed:      {args.bed or '(machine default)'}")
    if face_down:
        print(f"face down: {face_down}")
    print("settings: " + ", ".join(f"{k}={v}" for k, v in overrides.items()))

    proj = work / "project.3mf"
    proj.unlink(missing_ok=True)
    step1 = orca + ["--datadir", str(DATADIR),
                    "--load-settings", f"{work/'machine.json'};{work/'process.json'}",
                    "--load-filaments", str(work / "filament.json"),
                    *(["--ground-face-normal", face_down] if face_down else []),
                    "--arrange", "1", "--orient", "1" if args.orient else "0",
                    "--export-3mf", proj.name, "--outputdir", str(work), str(model_in)]
    if run(step1, work / "step1.log") != 0 or not proj.exists():
        print(f"SLICE FAILED (project step): {result_error(work)}\n  log: {work/'step1.log'}", file=sys.stderr)
        return 1

    resolved = work / "resolved.3mf"
    resolved.unlink(missing_ok=True)
    step2 = orca + ["--datadir", str(DATADIR), "--uptodate", "--export-3mf", resolved.name,
                    "--outputdir", str(work), str(proj)]
    if run(step2, work / "step2.log") != 0 or not resolved.exists():
        print(f"SLICE FAILED (resolve step): {result_error(work)}\n  log: {work/'step2.log'}", file=sys.stderr)
        return 1
    patched = work / "patched.3mf"
    # printer defaults first, so model SLICE_SETTINGS / --supports / --set can still override them
    overrides = {**printer_overrides(resolved, stub("filament", args.filament)["name"], pr["tweaks"]), **overrides}
    send_3mf = pr["upload"] == "flashforge"
    if send_3mf and args.upload:  # the 3mf's filament colour must match the slot mapping sent with it
        overrides.setdefault("filament_colour", [ff_cfg["color"]])
    patch_project(resolved, patched, overrides)

    step3 = orca + ["--datadir", str(DATADIR), "--slice", str(args.plate or 0), "--export-statistics",
                    *(["--min-save", "--export-3mf", "plate_1.3mf"] if send_3mf else []),
                    "--outputdir", str(outdir), str(patched)]
    if not args.no_strict:
        step3.insert(-1, "--strict")
    rc = run(step3, work / "step3.log")
    gcodes = sorted(outdir.glob("plate_*.gcode"))
    if rc != 0 or not gcodes:
        print(f"SLICE FAILED: {result_error(outdir)}\n  log: {work/'step3.log'}", file=sys.stderr)
        return 1

    if len(gcodes) > 1:
        print(f"SLICE FAILED: the parts need {len(gcodes)} plates. Print them one at a time with --plate 1 to "
              f"--plate {len(gcodes)}", file=sys.stderr)
        return 1

    # one model per run -> rename plate_1.* to <model>.*
    gcode = outdir / f"{args.model.stem}.gcode"
    stats_src = outdir / f"{gcodes[0].stem}.statistics.json"
    gcodes[0].replace(gcode)
    to_send = gcode
    if send_3mf:  # sliced 3mf: the gcode plus the filament list, which the AD5X needs to map filament -> IFS slot
        to_send = outdir / f"{args.model.stem}.3mf"
        if not (outdir / "plate_1.3mf").exists():
            print(f"SLICE FAILED: Orca wrote no 3mf\n  log: {work/'step3.log'}", file=sys.stderr)
            return 1
        (outdir / "plate_1.3mf").replace(to_send)
    stats = outdir / f"{args.model.stem}.statistics.json"
    if stats_src.exists():
        stats_src.replace(stats)
        s = json.loads(stats.read_text())["summary"]
        t = int(s["time"])
        print(f"time {t//3600}h{t%3600//60:02d}m, {s['weight']:.2f} g, {s['filaments'][0]['length']/1000:.2f} m, "
              f"{s['layer_count']} layers")
    hdr = re.findall(r"^; (?:nozzle_temperature|hot_plate_temp|curr_bed_type|printer_settings_id) = .*$",
                     gcode.read_text(errors="ignore"), re.M)
    print("\n".join(f"  {h[2:]}" for h in hdr))
    print(f"gcode: {gcode}")
    want = {"printer_settings_id": stub("machine", args.machine)["name"],
            "print_settings_id": stub("process", args.process)["name"],
            "filament_settings_id": stub("filament", args.filament)["name"],
            **{k: v for k, v in overrides.items() if isinstance(v, str) and "\n" not in v},
            **{k: ",".join(v) for k, v in overrides.items() if isinstance(v, list)}}
    text = gcode.read_text(errors="ignore")
    for key, name in want.items():
        m = re.search(rf"^; {key} = \"?(.*?)\"?$", text, re.M)
        if not m or m.group(1) != name:
            print(f"SETTING MISMATCH: {key} is {m.group(1) if m else None!r}, wanted {name!r}", file=sys.stderr)
            return 1
    # the UBL lines must land in the gcode body right after homing
    body = text.split("; EXECUTABLE_BLOCK_START", 1)[-1]
    if not re.search(r"^G28\b.*\n" + re.escape(UBL_AFTER_G28.split("\n")[0]), body, re.M) \
            and "G29 A" in overrides.get("machine_start_gcode", ""):
        print("START GCODE MISMATCH: no 'G29 L0' right after G28 in the gcode", file=sys.stderr)
        return 1
    print("SLICED OK")

    if args.upload:
        if pr["upload"] == "octoprint":
            return octoprint(to_send, args.print)
        if args.plate_clear:
            flashforge_plate_clear(ff_cfg)
        return flashforge(to_send, args.print, ff_cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
