#!/bin/bash -x
# Rough script to download latest file from onshape.com, slice it and print it 

#alias octoprint-cli=echo 
octoprint-cli connection connect
octoprint-cli connection connect
octoprint-cli connection connect
octoprint-cli -v temp bed  65
octoprint-cli -v temp extruder 180

./onshape.py
# TODO onshape.py should return this filename 
FILE="`ls -1tr ~/Downloads/N*.stl | tail -1`"

# Layer height from the filename, e.g. "Nozzle .12mm.stl" -> --layer .12 (otherwise slice.py's default)
LAYER=()
if [[ "$(basename "$FILE")" =~ (\.[0-9][0-9])mm ]]; then
    LAYER=(--layer "${BASH_REMATCH[1]}")
fi

~/src/build123d-investigation/scripts/slice.py --temp 210 --support tree --set brim_type=no_brim "${LAYER[@]}" --upload "$FILE"


