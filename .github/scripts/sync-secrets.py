#!/usr/bin/env python3
"""Fills the cluster's Secrets from Bitwarden, as kubernetes/secrets.toml lists them.

One read of the vault and one `kubectl apply` for all of them. A Secret is written only when
every value in it was found and is not empty: a failed lookup must never replace a working
value. What was left out is listed at the end and makes the run fail, after all the others are
written. These logs are public, so they get names and reasons, never values.

Needs bw, kubectl, and BW_CLIENTID, BW_CLIENTSECRET and BW_PASSWORD in the environment. With the word
"puffin" it fills those of the machine apart, over ssh.
"""
import base64
import json
import os
import pathlib
import subprocess
import sys
import tomllib

FOLDER = (sys.argv[1:] or ["kubernetes"])[0]
LIST = pathlib.Path(__file__).resolve().parents[2] / FOLDER / "secrets.toml"
KUBECTL = ["kubectl"] if FOLDER == "kubernetes" else ["ssh", f"root@{os.environ['PUFFIN_MACHINE_NAME']}", "k3s", "kubectl"]


def run(*command, stdin=None, **env):
    """Runs a command and returns its output. Its errors stay unprinted, as they can repeat a value."""
    done = subprocess.run(command, input=stdin, env={**os.environ, **env}, capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"::error::'{' '.join(command[:2])}' failed (exit {done.returncode})")
    return done.stdout


def vault():
    """Every item in the vault, by name. A name can have several."""
    subprocess.run(["bw", "logout"], capture_output=True)  # (a login left from before would be in the way)
    run("bw", "login", "--apikey")
    session = run("bw", "unlock", "--passwordenv", "BW_PASSWORD", "--raw").strip()
    run("bw", "sync", BW_SESSION=session)
    items = {}
    for item in json.loads(run("bw", "list", "items", BW_SESSION=session)):
        items.setdefault(item["name"], []).append(item)
    return items


def look_up(items, source):
    """The value a line of the list names: an item's password, or its notes after "notes:"."""
    name = source.removeprefix("notes:")
    found = items.get(name, [])
    if len(found) != 1:  # (with two of a name, either could be the wrong one)
        raise LookupError(f"{name} ({'no such item' if not found else f'{len(found)} items have this name'})")
    value = found[0].get("notes") if name != source else (found[0].get("login") or {}).get("password")
    if not value:
        raise LookupError(f"{name} (empty)")
    return value


def manifest(namespace, name, values):
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "type": "kubernetes.io/dockerconfigjson" if ".dockerconfigjson" in values else "Opaque",
        # Not in the nightly backup: this run restores them, so the backup need not hold every key to the house.
        "metadata": {"name": name, "namespace": namespace, "labels": {"velero.io/exclude-from-backup": "true"}},
        "data": {key: base64.b64encode(value.encode()).decode() for key, value in values.items()},
    }


def build(wanted, items):
    """The Secrets whose values are all there, and what is wrong with the others."""
    secrets, problems = [], []
    for namespace, names in wanted.items():
        for name, keys in names.items():
            values, missing = {}, []
            for key, source in keys.items():
                try:
                    values[key] = look_up(items, source)
                except LookupError as e:
                    missing.append(str(e))
            if missing:
                problems.append(f"{namespace}/{name}: {', '.join(missing)}")
            else:
                secrets.append(manifest(namespace, name, values))
    return secrets, problems


def main():
    wanted = tomllib.loads(LIST.read_text())
    secrets, problems = build(wanted, vault())
    there = run(*KUBECTL, "get", "namespaces", "-o", "name").split()
    for namespace in sorted(set(wanted) - {n.removeprefix("namespace/") for n in there}):  # (a new cluster has none of them yet)
        run(*KUBECTL, "create", "namespace", namespace)
    print(run(*KUBECTL, "apply", "-f", "-", stdin=json.dumps({"apiVersion": "v1", "kind": "List", "items": secrets})), end="")
    if problems:
        sys.exit("::error::not synced from Bitwarden, so the cluster keeps what it has: " + "; ".join(problems))


if __name__ == "__main__":
    main()
