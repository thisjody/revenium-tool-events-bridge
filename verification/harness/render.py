"""render.py NAME PORT DEST: write one harness instance (DEST/tools/ with its name, tool prefix and collector port).

NAME becomes the tool prefix (NAME_lookup, NAME_search, ...) and is how the reconciliation tells this instance's
rows from every other row in the Revenium team. Letters and digits only, so no instance's prefix is a prefix of
another's (soak1_ vs soak1_x_ would collide). PORT is the collector's OTLP/HTTP port on 127.0.0.1.
DEST must not exist.
"""
import os
import re
import sys


def main(argv):
    if len(argv) != 3:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    name, port, dest = argv
    if not re.fullmatch(r"[a-z][a-z0-9]{1,23}", name):
        print(f"render: NAME must be 2-24 lowercase letters/digits, starting with a letter (got {name!r})", file=sys.stderr)
        return 2
    if not (port.isdigit() and 1024 <= int(port) <= 65535):
        print(f"render: PORT must be 1024-65535 (got {port!r})", file=sys.stderr)
        return 2
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools")
    os.makedirs(os.path.join(dest, "tools"), exist_ok=False)
    for fn in sorted(os.listdir(src)):
        if fn.endswith((".py", ".yaml")):
            with open(os.path.join(src, fn)) as f:
                s = f.read().replace("@SOAK@", name).replace("@PORT@", port)
            with open(os.path.join(dest, "tools", fn), "w") as f:
                f.write(s)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
