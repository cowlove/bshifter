#!/bin/bash
SCRIPT_DIR="$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")"  # real location, even via a symlink
cd "$SCRIPT_DIR"

# Rough script to download latest file from onshape.com, slice it and print it

# ---- Defaults: edit these for one-off prints. "_" words in the filename override them. ----
PRINTER=printer1     # _printer1 / _printer2 (see PRINTERS below)
MATERIAL=pla         # _pla _silk _petg _tpu _abs _pp _ppgf (_pp/_ppgf: printer1 only)
LAYER=               # _.12mm         empty = the nozzle's standard (0.4: 0.20mm, 0.6: 0.30mm)
NOZZLE=              # _nozzle4 _nozzle6   nozzle on the printer; empty = 0.4. _nozzle6: printer1 only
TEMP=                # _215C          empty = the filament preset's (Ender PLA: 200)
SUPPORTS=tree        # _tree _normal _nosup
INFILL=              # _infill30      empty = the preset's (15%)
BRIM=no_brim         # _brim _nobrim
WALLS=               # _walls3        wall loops, 1-20; empty = the preset's (2)
SLOT=                # _slot1 .. _slot4   printer1's filament slot; empty = the one in ~/.config/flashforge-ad5x
ORIENT=()            # _orient _noorient   () = print as modelled; (--orient) = Orca auto-orients
SEND=(--upload --print)   # () = slice only; (--upload) = upload without starting

# Printers: filename word -> slice.py --printer name
declare -A PRINTERS=(
    [printer1]=ad5x       # Flashforge AD5X, stock profile, via its LAN API (~/.config/flashforge-ad5x)
    [printer2]=ender3v2   # Creality Ender-3 V2, via OctoPrint
)

# Silk PLA bonds poorly between layers: print it hotter and slower, with less fan, more
# walls and easier-to-remove supports. Used on top of the PLA preset, on the Ender only:
# the AD5X prints silk fine with its stock PLA preset, so there _silk is the same as _pla.
SILK_TEMP=225        # a _215C style word still wins
SILK_SETTINGS=(
    fan_min_speed=30 fan_max_speed=50
    inner_wall_speed=30 sparse_infill_speed=30
    wall_loops=4 support_top_z_distance=0.25
)

# Filename settings: "_" words, case-insensitive, any order, e.g.
#   "N0003 MyTestPrint _printer2 _brim _normal _.12mm _petg.stl"
# An unknown "_" word is ignored with a loud warning, repeated when the script ends.
# The same words with "-" instead of "_" on the command line override the filename:
#   dnp -brim -.12mm

# Apply one setting word (without its "_" or "-"); returns 1 if it isn't a known word.
apply_word() {
    local t="${1,,}"
    case "$t" in
        printer[0-9])           PRINTER=$t ;;
        .[0-9][0-9]mm|0.[0-9][0-9]mm|.[0-9][0-9][0-9]mm) LAYER="${t%mm}" ;;
        [0-9][0-9][0-9]c)       TEMP="${t%c}" ;;
        tree|normal)            SUPPORTS=$t ;;
        nosup|nosupport|nosupports) SUPPORTS=off ;;
        infill[0-9]|infill[0-9][0-9]|infill100) INFILL="${t#infill}%" ;;  # no "%": OnShape turns it into "_"
        brim)                   BRIM=outer_only ;;
        nobrim)                 BRIM=no_brim ;;
        slot[1-4])              SLOT=${t#slot} ;;
        nozzle4|nozzle6)        NOZZLE=0.${t#nozzle} ;;
        walls[1-9]|walls1[0-9]|walls20) WALLS=${t#walls} ;;
        orient)                 ORIENT=(--orient) ;;
        noorient)               ORIENT=() ;;
        pla|silk|petg|tpu|abs|pp|ppgf) MATERIAL=$t ;;
        *) return 1 ;;
    esac
}

usage() {
    local p d_layer="${LAYER:-standard for the nozzle (0.4: 0.20, 0.6: 0.30)}" d_infill="${INFILL:-preset default (15%)}"
    local d_temp="${TEMP:-filament preset default (Ender PLA: 200)}"
    local d_orient="as modelled"; (( ${#ORIENT[@]} )) && d_orient="Orca auto-orients"
    cat <<EOF
Usage: dnp [--help] [-word ...]

Downloads the left-most Part Studio of your most recent OnShape document as STL,
slices it with OrcaSlicer (slice.py) and sends it to the printer.

Print settings come from "_" words in the Part Studio (tab) name: any order,
upper or lower case, separated by spaces. For example:
    "rack guide _printer2 _petg _.12mm _brim _infill30"

The same words with "-" instead of "_" on the command line override the name:
    dnp -brim -.12mm        (brim and 0.12mm layers, whatever the name says)

  Word                     Sets                    Default (edit at the top of dnp.sh)
  _printer1 _printer2      printer                 ${PRINTER}
  _pla _silk _petg _tpu _abs  filament             ${MATERIAL}
  _pp _ppgf                PP / PP-GF, Orca's generic presets (printer1 only)
  _.12mm  (or _0.12mm)     layer height, mm        ${d_layer}
  _215C                    nozzle temperature, C   ${d_temp}
  _tree _normal _nosup     supports                ${SUPPORTS}
  _infill30                infill %, 0-100         ${d_infill}
  _walls3                  wall loops, 1-20        ${WALLS:-preset default (2)}
  _nozzle4 _nozzle6        nozzle size (_nozzle6: printer1 only)  ${NOZZLE:-0.4}
  _brim _nobrim            brim                    ${BRIM}
  _slot1 .. _slot4         filament slot (printer1 only)  ${SLOT:-from ~/.config/flashforge-ad5x}
  _orient _noorient        let Orca auto-orient    ${d_orient}

_silk on printer2 is PLA with settings for better layer adhesion: ${SILK_TEMP}C (unless
a temperature word is given), less fan, slower, 4 walls, looser supports.
On printer1 it is the same as _pla (stock preset).

Printers:
EOF
    for p in $(printf '%s\n' "${!PRINTERS[@]}" | sort); do
        printf '  _%-10s -> slice.py --printer %s\n' "$p" "${PRINTERS[$p]}"
    done
    cat <<EOF

Sending: ${SEND[*]:-slice only}
(printer1 needs ~/.config/flashforge-ad5x and LAN-only mode on; see slice.py).

Unknown "_" words in the name are ignored, with a warning at the start and end of
the output. An unknown "-" word on the command line stops before anything runs.
Avoid "%" in names (OnShape turns it into "_"); repeated spaces are fine.
EOF
}

# Command line: check everything before downloading or heating anything
for a in "$@"; do
    case "$a" in -h|--help) usage; exit 0 ;; esac
done
CLI_WORDS=()
for a in "$@"; do
    if [[ $a == -?* ]] && apply_word "${a#-}"; then
        CLI_WORDS+=("${a#-}")
    else
        echo "dnp: unknown option '$a' (see dnp --help)" >&2; exit 2
    fi
done
if [[ -z ${PRINTERS[$PRINTER]} ]]; then
    echo "dnp: no printer '$PRINTER' (have: ${!PRINTERS[*]})" >&2; exit 2
fi

# onshape.py prints progress (AutoWebDriver's debug included) to its output; the last
# line is the exact downloaded STL file name.  Anything else means failure.
if ! OUT=$(./onshape.py); then
    # don't fall through to slicing (and printing) whatever older download is newest
    echo "dnp.sh: onshape.py failed; nothing sliced or printed" >&2; exit 1
fi
FILE=${OUT##*$'\n'}   # last line of onshape.py's output
if [[ ! -s $FILE ]]; then
    echo "dnp.sh: onshape.py printed no file name; nothing sliced or printed" >&2; exit 1
fi

NAME="$(basename "$FILE" .stl)"
UNKNOWN=()
warn_unknown() {
    (( ${#UNKNOWN[@]} )) || return 0
    local on="" off=""
    [[ -t 2 ]] && on=$'\e[1;37;41m' off=$'\e[0m'
    {
        echo
        echo "${on}############################################################${off}"
        echo "${on}## WARNING: IGNORED UNKNOWN FILENAME SETTING(S): ${UNKNOWN[*]}${off}"
        echo "${on}## in: $NAME${off}"
        echo "${on}############################################################${off}"
        echo
    } >&2
}
trap warn_unknown EXIT   # repeat the warning at the very end, however the script exits
read -ra WORDS <<< "$NAME"
for w in "${WORDS[@]}"; do
    [[ $w == _* ]] || continue
    apply_word "${w#_}" || UNKNOWN+=("$w")
done
# command-line words win over the filename
for w in "${CLI_WORDS[@]}"; do apply_word "$w"; done
(( ${#CLI_WORDS[@]} )) && echo "dnp: command line overrides: ${CLI_WORDS[*]/#/-}" >&2
warn_unknown
SLICE_PRINTER="${PRINTERS[$PRINTER]}"
if [[ -z $SLICE_PRINTER ]]; then
    echo "dnp.sh: no printer '$PRINTER' (have: ${!PRINTERS[*]})" >&2; exit 1
fi

SLICE_MATERIAL=$MATERIAL
SILK_ARGS=()
if [[ $MATERIAL == silk ]]; then
    SLICE_MATERIAL=pla
    if [[ $SLICE_PRINTER == ender3v2 ]]; then
        TEMP="${TEMP:-$SILK_TEMP}"
        for kv in "${SILK_SETTINGS[@]}"; do SILK_ARGS+=(--set "$kv"); done
    fi
fi

ARGS=(--printer "$SLICE_PRINTER" --material "$SLICE_MATERIAL" "${SILK_ARGS[@]}" "${ORIENT[@]}"
      --supports "$SUPPORTS" --set "brim_type=$BRIM")
[[ -n $LAYER ]]  && ARGS+=(--layer "$LAYER")
[[ -n $TEMP ]]   && ARGS+=(--temp "$TEMP")
[[ -n $INFILL ]] && ARGS+=(--set "sparse_infill_density=$INFILL")
[[ -n $WALLS ]]  && ARGS+=(--set "wall_loops=$WALLS")
[[ -n $NOZZLE ]] && ARGS+=(--nozzle "$NOZZLE")

# Before the Ender preheats: slice.py only has PP presets for the AD5X
if [[ $MATERIAL == pp* && $SLICE_PRINTER != ad5x ]]; then
    echo "dnp: _$MATERIAL is only set up for printer1 (ad5x), not $PRINTER; nothing sliced or printed" >&2; exit 1
fi

if [[ ${NOZZLE:-0.4} != 0.4 && $SLICE_PRINTER != ad5x ]]; then
    echo "dnp: _nozzle${NOZZLE#0.} is only set up for printer1 (ad5x), not $PRINTER; nothing sliced or printed" >&2; exit 1
fi

if [[ -n $SLOT && $SLICE_PRINTER != ad5x ]]; then
    echo "dnp: ignoring slot $SLOT: $PRINTER has no filament slots" >&2
fi

case $SLICE_PRINTER in
    ender3v2)
        #alias octoprint-cli=echo
        octoprint-cli connection connect
        octoprint-cli connection connect
        octoprint-cli connection connect
        octoprint-cli -v temp bed  65
        octoprint-cli -v temp extruder 180
        ARGS+=("${SEND[@]}")
        ;;
    ad5x)
        ARGS+=("${SEND[@]}")
        # slice.py asks the printer about the slot, so it only takes --slot when sending
        [[ -n $SLOT && ${#SEND[@]} -gt 0 ]] && ARGS+=(--slot "$SLOT")
        ;;
esac

"$SCRIPT_DIR/slice.py" "${ARGS[@]}" "$FILE"
