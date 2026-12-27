#!/usr/bin/env python3
"""Deletes the objects `kubectl apply` could not change, so that it makes them anew.

A workload's selector and a role binding's role are immutable. When the manifest's differ from
the live ones (mostly after an app moves to another chart), apply fails with "field is
immutable". Nothing happens as long as they agree.

    replace-immutable.py manifest.yaml
"""
import json
import subprocess
import sys

import yaml

IMMUTABLE = {
    **dict.fromkeys(("Deployment", "StatefulSet", "DaemonSet"), lambda o: o["spec"]["selector"]["matchLabels"]),
    **dict.fromkeys(("RoleBinding", "ClusterRoleBinding"), lambda o: (o["roleRef"]["kind"], o["roleRef"]["name"])),
}


def place(o):
    return o["kind"], o["metadata"].get("namespace"), o["metadata"]["name"]


def main(manifest):
    with open(manifest) as f:
        wanted = [o for o in yaml.load_all(f, yaml.CSafeLoader) if o and o["kind"] in IMMUTABLE]
    listed = subprocess.run(["kubectl", "get", ",".join(IMMUTABLE), "-A", "-o", "json"], check=True, capture_output=True).stdout
    live = {place(o): o for o in json.loads(listed)["items"]}
    for o in wanted:
        kind, namespace, name = place(o)
        field = IMMUTABLE[kind]
        if (now := live.get(place(o))) and field(now) != field(o):
            print(f"{kind} {name}: {field(now)} becomes {field(o)}, so it is made anew", flush=True)
            subprocess.run(["kubectl", "delete", kind, name, *(["-n", namespace] if namespace else [])], check=True)


if __name__ == "__main__":
    main(sys.argv[1])
