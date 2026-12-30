"""python3 -m unittest discover -s .github/scripts -p 'test_*.py'

The scripts run as they are, against a kubectl, bw and kustomize that are made up here."""
import base64
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent

# Answers a command from answers.json (the first key that the command starts with), and writes down what it was asked.
FAKE = f"""#!{sys.executable}
import json, os, pathlib, sys
at, words = pathlib.Path(__file__).parent, " ".join([os.path.basename(__file__), *sys.argv[1:]])
given = sys.stdin.read() if "-f -" in words else ""
with open(at / "asked", "a") as f:
    f.write(json.dumps([words, given]) + "\\n")
for start, (code, answer) in json.loads((at / "answers.json").read_text()).items():
    if words.startswith(start):
        print(answer, file=sys.stderr if code else sys.stdout)
        sys.exit(code)
"""


class Fakes(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.at = pathlib.Path(folder.name)
        for name in ("kubectl", "bw", "kustomize", "ssh"):
            (self.at / name).write_text(FAKE)
            (self.at / name).chmod(0o755)

    def run_script(self, name, answers, *words):
        (self.at / "answers.json").write_text(json.dumps(answers))
        done = subprocess.run([sys.executable, HERE / name, *words], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              env={**os.environ, "PATH": f"{self.at}:{os.environ['PATH']}", "BW_PASSWORD": "x", "PUFFIN_MACHINE_NAME": "there"})
        asked = [json.loads(line) for line in (self.at / "asked").read_text().splitlines()]
        return done, asked


class Secrets(Fakes):
    WANTED = '[apps.good]\nkey = "app/key"\npair = "notes:app/pem"\n[apps.lost]\na = "app/key"\nb = "app/none"\n[apps.twice]\na = "app/two"\n[new.empty]\na = "app/blank"\n[new.pull]\n".dockerconfigjson" = "app/key"\n'
    ITEMS = [{"name": "app/key", "login": {"password": "s3cret"}}, {"name": "app/pem", "notes": "line\nline\n", "login": None},
             {"name": "app/two", "login": {"password": "1"}}, {"name": "app/two", "login": {"password": "2"}}, {"name": "app/blank", "login": {"password": ""}}]

    def sync(self, *folder, **changed):
        scripts = self.at / ".github/scripts"
        scripts.mkdir(parents=True)
        (scripts / "sync-secrets.py").write_text((HERE / "sync-secrets.py").read_text())
        for name in ("kubernetes", "puffin"):
            (self.at / name).mkdir()
            (self.at / name / "secrets.toml").write_text(self.WANTED if name == "kubernetes" else '[apps.own]\nkey = "app/key"\n')
        return self.run_script(scripts / "sync-secrets.py", {
            "bw unlock": [0, "session"], "bw list": [0, json.dumps(self.ITEMS)], "kubectl get namespaces": [0, "namespace/apps"], "kubectl apply": [0, "applied"], **changed}, *folder)

    def test_only_whole_secrets_are_written(self):
        done, asked = self.sync()
        applied = {s["metadata"]["name"]: s for words, given in asked if words.startswith("kubectl apply") for s in json.loads(given)["items"]}
        self.assertEqual(sorted(applied), ["good", "pull"])
        self.assertEqual({k: base64.b64decode(v).decode() for k, v in applied["good"]["data"].items()}, {"key": "s3cret", "pair": "line\nline\n"})
        self.assertEqual((applied["good"]["type"], applied["pull"]["type"]), ("Opaque", "kubernetes.io/dockerconfigjson"))
        self.assertEqual(applied["good"]["metadata"]["labels"], {"velero.io/exclude-from-backup": "true"})
        self.assertIn("kubectl create namespace new", [words for words, _ in asked])

    def test_the_run_fails_and_says_what_is_missing(self):
        done, _ = self.sync()
        self.assertEqual(done.returncode, 1)
        for part in ("apps/lost: app/none (no such item)", "apps/twice: app/two (2 items have this name)", "new/empty: app/blank (empty)"):
            self.assertIn(part, done.stderr)
        self.assertNotIn("s3cret", done.stdout + done.stderr)

    def test_the_machine_apart_gets_its_own_over_ssh(self):
        done, asked = self.sync("puffin", **{"ssh root@there k3s kubectl": [0, ""]})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([words.split(" ")[:5] for words, given in asked if given], [["ssh", "root@there", "k3s", "kubectl", "apply"]])
        self.assertFalse([words for words, _ in asked if words.startswith("kubectl")])

    def test_an_error_is_not_repeated(self):
        done, _ = self.sync(**{"kubectl apply": [1, "invalid: s3cret"]})
        self.assertEqual(done.returncode, 1)
        self.assertIn("'kubectl apply' failed", done.stderr)
        self.assertNotIn("s3cret", done.stdout + done.stderr)


def workload(name, app, kind="Deployment"):
    return {"apiVersion": "apps/v1", "kind": kind, "metadata": {"name": name, "namespace": "apps"}, "spec": {"selector": {"matchLabels": {"app": app}}}}


class Deploy(Fakes):
    OBJECTS = [{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "apps"}}, workload("same", "a"), workload("moved", "new"), workload("fresh", "a"),
               *({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": f"c{i}", "namespace": "apps"}} for i in range(20))]
    LIVE = {"items": [workload("same", "a"), workload("moved", "old")]}
    VOLUMES = {"items": [{"metadata": {"name": n}, "spec": {"persistentVolumeReclaimPolicy": p}} for n, p in (("kept", "Retain"), ("loose", "Delete"))]}

    def deploy(self, *words, objects=OBJECTS, **changed):
        return self.run_script("deploy.py", {
            "kustomize": [0, "\n---\n".join(map(json.dumps, objects))], "kubectl get pv": [0, json.dumps(self.VOLUMES)], "kubectl get Deployment": [0, json.dumps(self.LIVE)],
            "kubectl apply": [0, "configmap/x unchanged"], **changed}, *words)

    def test_everything_is_applied_once_the_namespaces_first(self):
        done, asked = self.deploy()
        self.assertEqual(done.returncode, 0, done.stderr)
        parts = [[json.loads(o)["metadata"]["name"] for o in given.split("\n---\n")] for words, given in asked if words.startswith("kubectl apply")]
        self.assertEqual(parts[0], ["apps"])
        self.assertEqual(sorted(sum(parts, [])), sorted(o["metadata"]["name"] for o in self.OBJECTS))

    def test_only_what_cannot_change_is_made_anew(self):
        _, asked = self.deploy()
        self.assertEqual([words for words, _ in asked if "delete" in words], ["kubectl delete Deployment moved -n apps"])

    def test_a_storage_class_cannot_change_either(self):
        drawn, live = ({"apiVersion": "storage.k8s.io/v1", "kind": "StorageClass", "metadata": {"name": "disk"}, "reclaimPolicy": p} for p in ("Retain", "Delete"))
        _, asked = self.deploy(objects=[drawn], **{"kubectl get Deployment": [0, json.dumps({"items": [live]})]})
        self.assertEqual([words for words, _ in asked if "delete" in words], ["kubectl delete StorageClass disk"])

    def test_every_volume_is_kept(self):
        _, asked = self.deploy()
        self.assertEqual([words.split()[:4] for words, _ in asked if "patch" in words], [["kubectl", "patch", "pv", "loose"]])

    def test_a_dry_run_changes_nothing(self):
        _, asked = self.deploy("--dry-run")
        self.assertEqual([words for words, _ in asked if words.startswith("kubectl") and " get " not in words and "--dry-run=server" not in words], [])

    def test_what_fails_is_tried_once_more_and_then_fails_the_run(self):
        done, asked = self.deploy(**{"kubectl apply": [1, "no such kind"], "kubectl wait": [1, "timed out"]})
        self.assertEqual(done.returncode, 1)
        self.assertIn("no such kind", done.stderr)
        self.assertEqual(sum(words.startswith("kubectl apply") for words, _ in asked), 1 + 8 + 8)

    def test_the_same_object_twice_is_refused(self):
        done, asked = self.deploy(objects=[*self.OBJECTS, self.OBJECTS[1]])
        self.assertEqual(done.returncode, 1)
        self.assertEqual([words for words, _ in asked if words.startswith("kubectl")], [])


class Charts(Fakes):
    # What kustomize does with a chart it lacks: fetches it next to the kustomization that names it.
    KUSTOMIZE = "#!/bin/sh\nmkdir -p kubernetes/app/charts/demo-2.0/demo && echo new > kubernetes/app/charts/demo-2.0/demo/Chart.yaml\n"

    def setUp(self):
        super().setUp()
        for folder in (".github/scripts", "kubernetes/app/charts/demo-1.0/demo"):
            (self.at / folder).mkdir(parents=True)
        (self.at / ".github/scripts/charts-lock.py").write_text((HERE / "charts-lock.py").read_text())
        (self.at / "kubernetes/app/charts/demo-1.0/demo/Chart.yaml").write_text("old\n")
        (self.at / "kubernetes/app/kustomization.yaml").write_text("helmCharts:\n  - name: demo\n    repo: https://example.com\n    version: '2.0'\n")
        (self.at / "kustomize").write_text(self.KUSTOMIZE)

    def lock(self, how):
        return subprocess.run([sys.executable, self.at / ".github/scripts/charts-lock.py", how], capture_output=True, text=True,
                              cwd=self.at, env={**os.environ, "PATH": f"{self.at}:{os.environ['PATH']}"})

    def test_a_new_version_replaces_the_old_one(self):
        self.assertEqual(self.lock("--write").returncode, 0)
        self.assertEqual([p.name for p in (self.at / "kubernetes/app/charts").iterdir()], ["demo-2.0"])
        self.assertEqual(self.lock("--check").returncode, 0)

    def test_a_chart_altered_by_hand_is_noticed(self):
        self.lock("--write")
        (self.at / "kubernetes/app/charts/demo-2.0/demo/Chart.yaml").write_text("altered\n")
        done = self.lock("--check")
        self.assertEqual(done.returncode, 1)
        self.assertIn("contents changed", done.stdout)


if __name__ == "__main__":
    unittest.main()
