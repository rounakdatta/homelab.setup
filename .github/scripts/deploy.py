#!/usr/bin/env python3
"""Makes the cluster that kubectl points at what kubernetes/ says.

    deploy.py             renders it and applies it
    deploy.py --dry-run   asks the cluster what that would change, and changes nothing
    deploy.py puffin      the same for the work computer's own cluster, puffin/

Needs kustomize, helm (kustomize calls it; the charts are in the tree, so nothing is fetched),
kubectl and PyYAML.
"""
import json
import pathlib
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import yaml

FOLDER = next((word for word in sys.argv[1:] if not word.startswith("-")), "kubernetes")
MANIFESTS = pathlib.Path(__file__).resolve().parents[2] / FOLDER
DRY = ["--dry-run=server"] if "--dry-run" in sys.argv[1:] else []

# What other objects need to be there before them.
FIRST = ("Namespace", "CustomResourceDefinition", "StorageClass")

# What an object cannot change once it exists. When the manifest says otherwise, mostly because an
# app moved to another chart, the object is deleted and made anew.
FIXED = {
    **dict.fromkeys(("Deployment", "StatefulSet", "DaemonSet"), lambda o: o["spec"]["selector"].get("matchLabels")),
    **dict.fromkeys(("RoleBinding", "ClusterRoleBinding"), lambda o: (o["roleRef"]["kind"], o["roleRef"]["name"])),
    "StorageClass": lambda o: o.get("reclaimPolicy"),
}


def kubectl(*words):
    return subprocess.run(["kubectl", *words], check=True, stdout=subprocess.PIPE, text=True).stdout


def place(o):
    return o["kind"], o["metadata"].get("namespace"), o["metadata"]["name"]


def keep_volumes():
    """No volume may take its data along when its claim is deleted. New ones are born that way
    (infrastructure/local-path); this is for any that was not."""
    for volume in json.loads(kubectl("get", "pv", "-o", "json"))["items"]:
        if volume["spec"]["persistentVolumeReclaimPolicy"] != "Retain":
            print(kubectl("patch", "pv", volume["metadata"]["name"], *DRY, "-p", '{"spec": {"persistentVolumeReclaimPolicy": "Retain"}}'), end="")


def replace_fixed(objects):
    live = {place(o): o for o in json.loads(kubectl("get", ",".join(FIXED), "-A", "-o", "json"))["items"]}
    for o in objects:
        kind, namespace, name = place(o)
        if kind in FIXED and (now := live.get(place(o))) and FIXED[kind](now) != FIXED[kind](o):
            print(f"{kind} {name}: {FIXED[kind](now)} becomes {FIXED[kind](o)}, so it is made anew")
            print(kubectl("delete", kind, name, *DRY, *(["-n", namespace] if namespace else [])), end="")


def apply(texts, hands=8):
    """Applies the objects and says whether all went in. kubectl takes them one by one, and each is
    a trip to the cluster and back, so several of it share them."""
    def one(part):
        done = subprocess.run(["kubectl", "apply", *DRY, "-f", "-"], input="\n---\n".join(part), capture_output=True, text=True)
        return done.returncode == 0, done.stdout.splitlines(), done.stderr

    with ThreadPoolExecutor(hands) as pool:
        results = list(pool.map(one, filter(None, (texts[i::hands] for i in range(hands)))))
    lines = [line for _, out, _ in results for line in out]
    print("\n".join(sorted(line for line in lines if " unchanged" not in line)))
    print(f"{sum(' unchanged' in line for line in lines)} of {len(texts)} unchanged")
    print("".join(errors for _, _, errors in results), end="", file=sys.stderr)
    return all(ok for ok, _, _ in results)


def main():
    render = subprocess.run(["kustomize", "build", "--enable-helm", MANIFESTS], check=True, stdout=subprocess.PIPE, text=True).stdout
    texts = render.split("\n---\n")
    objects = [yaml.load(text, yaml.CSafeLoader) for text in texts]
    if twice := [p for p, n in Counter(map(place, objects)).items() if n > 1]:
        sys.exit(f"::error::in the manifest more than once: {twice}")
    keep_volumes()
    replace_fixed(objects)
    first = [text for text, o in zip(texts, objects) if o["kind"] in FIRST]
    rest = [text for text, o in zip(texts, objects) if o["kind"] not in FIRST]
    if not (apply(first) & apply(rest)):
        # On a new cluster what depends on a CRD in this same manifest fails the first time.
        print("not all went in, so once more")
        subprocess.run(["kubectl", "wait", "--for=condition=Established", "crd", "--all", "--timeout=60s"])
        if not apply(texts):
            sys.exit("::error::some objects could not be applied")


if __name__ == "__main__":
    main()
