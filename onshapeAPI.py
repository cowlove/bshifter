#!/usr/bin/python3 -u
"""Export a Part Studio from Onshape via the REST API (no browser).

Finds a Part Studio by name glob across all documents (most recent first),
downloads its STL to ~/Downloads using the same N#### versioning as
onshape.py, validates it with stl_bbox, and prints the file path as the
last line of stdout (the dnp.sh caller contract). Progress and warnings
go to stderr.

Config: ~/.config/onshape-api -- two lines: Onshape access key, secret key.
Keys: Onshape website -> Settings -> My Account -> API keys.

Env knobs:
  ONSHAPE_API_TIE_WINDOW seconds (default 60); if the two newest matching
                         candidates are this close in document modification
                         time, refuse to guess and list them instead
  ONSHAPE_API_MAX_DOCS   how many documents to scan (default 200)

Usage: onshapeAPI.py [--list] [--scale FACTOR] <name-glob>
"""
import base64
import calendar
import fnmatch
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API_ROOT = "https://cad.onshape.com/api"
CONFIG_FILE = os.path.expanduser("~/.config/onshape-api")
DOWNLOADS = Path(os.path.expanduser("~/Downloads"))
PAGE_LIMIT = 20
DOC_DELAY = 0.15
MAX_REDIRECTS = 5
MAX_RETRIES = 4
USER_AGENT = "bshifter-onshapeAPI/0.1"

USAGE = """usage: onshapeAPI.py [--list] [--scale FACTOR] <name-glob>

Finds Part Studios whose name matches <name-glob> (fnmatch syntax, e.g.
'bracket*' or '*v2') across your Onshape documents and exports the match
as an STL to ~/Downloads/N#### <name>.stl.

  --list          list matches (name, document, last modified) without exporting
  --scale FACTOR  multiply every coordinate of the exported STL by FACTOR,
                  client-side after download (e.g. --scale 25.4 when the
                  export comes back in inches but the slicer wants mm)

If several Part Studios match, the one in the most recently modified
document wins -- unless the top two candidates are within
ONSHAPE_API_TIE_WINDOW seconds (default 60) of each other, in which case
the run fails and lists them. Prefer unique Part Studio names.

Config: ~/.config/onshape-api (access key, secret key).
Env: ONSHAPE_API_TIE_WINDOW=60, ONSHAPE_API_MAX_DOCS=200
"""


def env_num(name, default, cast):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return cast(raw)
    except ValueError:
        sys.exit("onshapeAPI: %s must be a number, got %r" % (name, raw))


TIE_WINDOW = env_num("ONSHAPE_API_TIE_WINDOW", 60.0, float)
MAX_DOCS = env_num("ONSHAPE_API_MAX_DOCS", 200, int)


def usage_error(msg=""):
    if msg:
        print("onshapeAPI: " + msg, file=sys.stderr)
    print(USAGE.strip(), file=sys.stderr)
    sys.exit(2)


def load_keys():
    try:
        lines = open(CONFIG_FILE).read().splitlines()
    except OSError:
        sys.exit(
            "onshapeAPI: missing config file %s\n"
            "  Create it with two lines: Onshape access key, then secret key.\n"
            "  Keys: Onshape website -> Settings -> My Account -> API keys.\n"
            "  Then run: chmod 600 %s" % (CONFIG_FILE, CONFIG_FILE))
    values = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        m = re.match(r"^[A-Za-z][\w -]*[:=]\s*(.+)$", line)
        if m:
            line = m.group(1).strip()
        if len(line) >= 2 and line[0] == line[-1] and line[0] in "\"'":
            line = line[1:-1].strip()
        if line:
            values.append(line)
    if len(values) > 2:
        print("onshapeAPI: warning: %s holds %d values; using the first two"
              % (CONFIG_FILE, len(values)), file=sys.stderr)
    if len(values) < 2 or not values[0] or not values[1]:
        sys.exit("onshapeAPI: %s must hold an access key and a secret key "
                 "(Onshape -> Settings -> My Account -> API keys)" % CONFIG_FILE)
    ak, sk = values
    if ak.startswith("PUT_") or sk.startswith("PUT_"):
        sys.exit("onshapeAPI: %s still holds placeholder keys" % CONFIG_FILE)
    token = base64.b64encode((ak + ":" + sk).encode()).decode()
    return {"Authorization": "Basic " + token, "User-Agent": USER_AGENT}


class ApiError(Exception):
    def __init__(self, code, url, body):
        self.code = code
        self.url = url
        self.body = body
        super().__init__("HTTP %s for %s: %s" % (code, url, body[:200]))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Make 3xx surface as HTTPError so we can re-send the auth header."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(NoRedirect())


def http_get(url, headers):
    retries = 0
    hops = 0
    while True:
        try:
            req = urllib.request.Request(url, headers=headers)
            with OPENER.open(req, timeout=60) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            try:
                body = e.read()
            except Exception:
                body = b""
            snippet = body[:200].decode("utf-8", "replace")
            if e.code in (301, 302, 303, 307, 308):
                loc = e.headers.get("Location")
                hops += 1
                if not loc or hops > MAX_REDIRECTS:
                    raise ApiError(e.code, url, snippet)
                url = urllib.parse.urljoin(url, loc)
                continue
            if e.code == 429 and retries < MAX_RETRIES:
                retries += 1
                wait = 2.0
                ra = e.headers.get("Retry-After")
                if ra:
                    try:
                        wait = min(float(ra), 30.0)
                    except ValueError:
                        pass
                print("onshapeAPI: rate limited; waiting %.1fs (retry %d/%d)"
                      % (wait, retries, MAX_RETRIES), file=sys.stderr)
                time.sleep(wait)
                continue
            raise ApiError(e.code, url, snippet)
        except urllib.error.URLError as e:
            raise ApiError(-1, url, str(getattr(e, "reason", e)))


def get_json(url, headers):
    data = http_get(url, headers)
    try:
        return json.loads(data)
    except ValueError:
        raise ApiError(-1, url, "invalid JSON: %.200r" % data)


def fetch_documents(headers):
    # No server-side sort: this endpoint 500s on sortColumn=modifiedTimestamp.
    # Recency tie-breaking is client-side on each document's modifiedTimestamp.
    # The v10 endpoint returns a paginated envelope: {href, items, next, previous}.
    docs = []
    url = "%s/v10/documents?limit=%d&offset=0" % (API_ROOT, PAGE_LIMIT)
    while url and len(docs) < MAX_DOCS:
        page = get_json(url, headers)
        if isinstance(page, dict):
            items = page.get("items")
            if not isinstance(items, list):
                raise ApiError(-1, url, "expected an 'items' list in the response, got %s"
                               % type(items).__name__)
            page = items
        if not isinstance(page, list):
            raise ApiError(-1, url, "expected a list of documents, got %s"
                           % type(page).__name__)
        docs.extend(page)
        if len(page) < PAGE_LIMIT or len(docs) >= MAX_DOCS:
            break
        # Follow the server's next link if present, else fall back to offset math.
        # (We don't parse the link — it may point at /api/ not /api/v10/.)
        url = "%s/v10/documents?limit=%d&offset=%d" % (API_ROOT, PAGE_LIMIT, len(docs))
    if len(docs) >= MAX_DOCS:
        print("onshapeAPI: warning: scanned only the first %d documents "
              "(ONSHAPE_API_MAX_DOCS); consider a more specific glob" % MAX_DOCS,
              file=sys.stderr)
    if not docs:
        print("onshapeAPI: warning: the document list came back empty",
              file=sys.stderr)
    return docs


def doc_modified_epoch(doc):
    """v10 document objects carry modifiedAt as an ISO-8601 string, not epoch ms."""
    s = doc.get("modifiedAt")
    if not s or not isinstance(s, str):
        return 0
    try:
        dt = time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")
        # The trailing '+00:00' means UTC; strptime treats it as local, so
        # re-parse as UTC via calendar.timegm on a naive UTC tuple.
        return calendar.timegm(dt)
    except ValueError:
        return 0


def part_studios(doc, headers):
    did = doc["id"]
    wid = (doc.get("defaultWorkspace") or {}).get("id")
    if not wid:
        return []
    elements = get_json("%s/v10/documents/d/%s/w/%s/elements" % (API_ROOT, did, wid),
                        headers)
    modified = doc_modified_epoch(doc)
    out = []
    for el in elements if isinstance(elements, list) else []:
        etype = re.sub(r"[^A-Za-z0-9]", "", str(el.get("elementType", ""))).lower()
        if etype == "partstudio" and el.get("id"):
            out.append({
                "doc_id": did,
                "workspace_id": wid,
                "element_id": el["id"],
                "name": el.get("name", ""),
                "doc_name": doc.get("name", ""),
                "modified": modified,
            })
    return out


def fmt_when(epoch_seconds):
    if not epoch_seconds:
        return "unknown"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch_seconds))


def scale_stl(path, factor):
    """Multiply every vertex coordinate of an ASCII STL by factor, in place.

    Facet normals are direction-only and unaffected by uniform scaling, so
    only vertex lines are rewritten. Returns the number of vertices scaled.
    """
    data = path.read_bytes()
    if b"endsolid" not in data:
        sys.exit("onshapeAPI: --scale only supports ASCII STL, but %s does "
                 "not look like one (no 'endsolid' found)" % path)
    out = []
    scaled = 0
    for line in data.split(b"\n"):
        stripped = line.strip()
        if stripped.startswith(b"vertex"):
            parts = stripped.split()
            if len(parts) >= 4:
                try:
                    nums = [float(p.decode("ascii", "replace")) * factor
                            for p in parts[1:4]]
                except ValueError:
                    sys.exit("onshapeAPI: --scale hit a malformed vertex "
                             "line in %s: %.80r" % (path, stripped))
                parts[1:4] = [("%.9g" % v).encode() for v in nums]
                line = b"  " + b" ".join(parts)
                scaled += 1
        out.append(line)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(b"\n".join(out))
    tmp.replace(path)
    return scaled


def main(argv):
    list_mode = False
    pattern = None
    scale = 1.0
    args = list(argv)
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--list":
            list_mode = True
        elif arg == "--scale":
            if i + 1 >= len(args) or args[i + 1].startswith("-"):
                usage_error("--scale needs a factor, e.g. --scale 25.4")
            try:
                scale = float(args[i + 1])
            except ValueError:
                usage_error("--scale factor must be a number, got %r"
                            % args[i + 1])
            i += 1
        elif arg.startswith("-"):
            usage_error("unknown option %r" % arg)
        elif pattern is None:
            pattern = arg
        else:
            usage_error("unexpected extra argument %r" % arg)
        i += 1
    if not math.isfinite(scale) or scale <= 0:
        usage_error("--scale factor must be a positive finite number, got %r"
                    % scale)
    if pattern is None and not list_mode:
        usage_error()
    if pattern is None:
        pattern = "*"

    headers = load_keys()
    print("onshapeAPI: fetching document list...", file=sys.stderr)
    docs = fetch_documents(headers)
    print("onshapeAPI: scanning %d documents for Part Studios matching %r..."
          % (len(docs), pattern), file=sys.stderr)

    matches = []
    for i, doc in enumerate(docs, 1):
        try:
            matches.extend(part_studios(doc, headers))
        except ApiError as e:
            if e.code == 401:
                sys.exit("onshapeAPI: authentication failed (HTTP 401); "
                         "check the keys in %s" % CONFIG_FILE)
            print("onshapeAPI: warning: skipping document %r (%s): HTTP %s"
                  % (doc.get("name", "?"), doc.get("id", "?"), e.code),
                  file=sys.stderr)
        if i % 10 == 0:
            print("onshapeAPI: ...scanned %d/%d documents" % (i, len(docs)),
                  file=sys.stderr)
        if i < len(docs):
            time.sleep(DOC_DELAY)

    matched = [ps for ps in matches
               if fnmatch.fnmatchcase(ps["name"].lower(), pattern.lower())]

    if list_mode:
        if not matched:
            print("no Part Studios match %r" % pattern)
            return 0
        for ps in sorted(matched, key=lambda p: p["modified"], reverse=True):
            print("%s\t[%s]\tlast modified %s"
                  % (ps["name"], ps["doc_name"], fmt_when(ps["modified"])))
        return 0

    if not matched:
        sys.exit("onshapeAPI: no Part Studio matches %r; "
                 "run with --list to see what exists" % pattern)

    if len(matched) == 1:
        chosen = matched[0]
    else:
        matched.sort(key=lambda p: p["modified"], reverse=True)
        top, second = matched[0], matched[1]
        if abs(top["modified"] - second["modified"]) <= TIE_WINDOW:
            sys.exit(
                "onshapeAPI: %d Part Studios match %r and the two newest are "
                "within %.0f s of each other:\n"
                "  %s in document %r (last modified %s)\n"
                "  %s in document %r (last modified %s)\n"
                "Use a more specific glob, or rename one of them."
                % (len(matched), pattern, TIE_WINDOW,
                   top["name"], top["doc_name"], fmt_when(top["modified"]),
                   second["name"], second["doc_name"], fmt_when(second["modified"])))
        chosen = top
        print("onshapeAPI: %d Part Studios match %r; picking the most recently "
              "modified: %r in document %r. Others: %s"
              % (len(matched), pattern, chosen["name"], chosen["doc_name"],
                 ", ".join(p["name"] for p in matched[1:])), file=sys.stderr)

    file_stem = " ".join(chosen["name"].split())
    if not DOWNLOADS.is_dir():
        sys.exit("onshapeAPI: downloads directory %s does not exist" % DOWNLOADS)
    ver = 1
    for f in os.listdir(DOWNLOADS):
        m = re.match(r"N(\d+) " + re.escape(file_stem) + r"\.stl", f)
        if m:
            ver = max(ver, int(m.group(1)) + 1)
    dest = DOWNLOADS / ("N%04d %s.stl" % (ver, file_stem))

    # No units= param: the export endpoint rejects it with 400 "Export
    # failed"; server default (the workspace's units) exports fine.
    url = ("%s/v6/partstudios/d/%s/w/%s/e/%s/stl"
           "?mode=text&grouping=true&scale=1"
           % (API_ROOT, chosen["doc_id"], chosen["workspace_id"],
              chosen["element_id"]))
    print("onshapeAPI: exporting %r from document %r ..."
          % (chosen["name"], chosen["doc_name"]), file=sys.stderr)
    data = http_get(url, headers)
    if not data.startswith(b"solid"):
        sys.exit("onshapeAPI: unexpected export payload (not an ASCII STL): "
                 "%.120r" % data)
    tmp = dest.with_name(dest.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(dest)

    if scale != 1.0:
        n = scale_stl(dest, scale)
        print("onshapeAPI: scaled %d vertices by x%g (client-side)"
              % (n, scale), file=sys.stderr)

    if shutil.which("stl_bbox"):
        proc = subprocess.run(["stl_bbox", str(dest)], capture_output=True)
        if proc.returncode != 0:
            dest.unlink(missing_ok=True)
            sys.exit("onshapeAPI: stl_bbox rejected %s:\n%s"
                     % (dest, (proc.stderr or proc.stdout)
                        .decode("utf-8", "replace")[:400]))
    else:
        print("onshapeAPI: warning: stl_bbox not found; skipping STL validation",
              file=sys.stderr)

    print(dest)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))