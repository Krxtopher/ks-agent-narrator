"""A stand-in for macOS's /usr/bin/security, so tests never touch the real
Keychain. Items live in $FAKE_KEYCHAIN (JSON); every argv is logged to
$FAKE_KEYCHAIN.argv so tests can check secrets never appear in it."""

import json
import os
import shlex
import sys

store_path = os.environ["FAKE_KEYCHAIN"]


def load():
    try:
        with open(store_path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save(items):
    with open(store_path, "w") as f:
        json.dump(items, f)


def opts(args):
    out, i = {}, 0
    while i < len(args):
        if args[i] in ("-s", "-a", "-l", "-w") and i + 1 < len(args):
            out[args[i]] = args[i + 1]
            i += 2
        else:
            i += 1
    return out


def run(args):
    items = load()
    cmd, o = args[0], opts(args[1:])
    key = f"{o.get('-s')}/{o.get('-a')}"
    if cmd == "find-generic-password":
        if key not in items:
            print("security: The specified item could not be found in the keychain.", file=sys.stderr)
            return 44
        print(items[key])
        return 0
    if cmd == "add-generic-password":
        items[key] = o["-w"]
        save(items)
        return 0
    if cmd == "delete-generic-password":
        if items.pop(key, None) is None:
            return 44
        save(items)
        return 0
    return 1


with open(store_path + ".argv", "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
if sys.argv[1:] == ["-i"]:
    code = 0
    for line in sys.stdin:
        if line.strip():
            code = run(shlex.split(line)) or code
    sys.exit(code)
sys.exit(run(sys.argv[1:]))
