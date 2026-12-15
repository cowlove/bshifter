#!/bin/bash
SCRIPT_DIR="$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")"  # real location, even via a symlink
cd "$SCRIPT_DIR"

# Rough script to download latest file from onshape.com, slice it and print it

# ---- Defaults: edit these for one-off prints. "_" words in the filename override them. ----
PRINTER=printer1     # _printer1 / _printer2 (see PRINTERS below)
MATERIAL=pla         # _pla _petg _tpu _abs
LAYER=               # _.12mm         empty = 0.20mm
TEMP=                # _215C          empty = the filament preset's (Ender PLA: 200)
SUPPORTS=tree        # _tree _normal _nosup
INFILL=              # _infill30      empty = the preset's (15%)
BRIM=no_brim         # _brim _nobrim
ORIENT=(--orient)    # Orca auto-orients the part; set to () to print as modelled
SEND=(--upload --print)   # () = slice only; (--upload) = upload without starting

# Printers: filename word -> slice.py --printer name
declare -A PRINTERS=(
    [printer1]=ender3v2   # Creality Ender-3 V2, via OctoPrint
    [printer2]=ad5x       # Flashforge AD5X, stock profile; sending not set up yet, so slice only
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
        pla|petg|tpu|abs)       MATERIAL=$t ;;
        *) return 1 ;;
    esac
}

usage() {
    local p d_layer="${LAYER:-0.20 (slice.py default)}" d_infill="${INFILL:-preset default (15%)}"
    local d_temp="${TEMP:-filament preset default (Ender PLA: 200)}"
    cat <<EOF
Usage: dnp [--help] [-word ...]

Downloads the left-most Part Studio of your most recent OnShape document as STL,
slices it with OrcaSlicer (scripts/slice.py) and sends it to the printer.

Print settings come from "_" words in the Part Studio (tab) name: any order,
upper or lower case, separated by spaces. For example:
    "rack guide _printer2 _petg _.12mm _brim _infill30"

The same words with "-" instead of "_" on the command line override the name:
    dnp -brim -.12mm        (brim and 0.12mm layers, whatever the name says)

  Word                     Sets                    Default (edit at the top of dnp.sh)
  _printer1 _printer2      printer                 ${PRINTER}
  _pla _petg _tpu _abs     filament                ${MATERIAL}
  _.12mm  (or _0.12mm)     layer height, mm        ${d_layer}
  _215C                    nozzle temperature, C   ${d_temp}
  _tree _normal _nosup     supports                ${SUPPORTS}
  _infill30                infill %, 0-100         ${d_infill}
  _brim _nobrim            brim                    ${BRIM}

Printers:
EOF
    for p in $(printf '%s\n' "${!PRINTERS[@]}" | sort); do
        printf '  _%-10s -> slice.py --printer %s\n' "$p" "${PRINTERS[$p]}"
    done
    cat <<EOF

Always: Orca auto-orients the part. Sending: ${SEND[*]:-slice only} (printer1 only;
printer2 is slice only until sending to it is set up).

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

if ! ./onshape.py; then
    # don't fall through to slicing (and printing) whatever older download is newest
    echo "dnp.sh: onshape.py failed; nothing sliced or printed" >&2; exit 1
fi
# TODO onshape.py should return this filename
FILE="`ls -1tr ~/Downloads/N*.stl | tail -1`"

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

ARGS=(--printer "$SLICE_PRINTER" --material "$MATERIAL" "${ORIENT[@]}"
      --supports "$SUPPORTS" --set "brim_type=$BRIM")
[[ -n $LAYER ]]  && ARGS+=(--layer "$LAYER")
[[ -n $TEMP ]]   && ARGS+=(--temp "$TEMP")
[[ -n $INFILL ]] && ARGS+=(--set "sparse_infill_density=$INFILL")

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
        echo "dnp.sh: $PRINTER ($SLICE_PRINTER): slicing only, sending to this printer isn't set up yet" >&2
        ;;
esac

~/src/build123d-investigation/scripts/slice.py "${ARGS[@]}" "$FILE"
