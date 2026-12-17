"""Smoke-test candidate wheel and source distribution in clean venvs.

Run after python -m build. Does not publish anything.
"""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import venv


def main():
    root = Path(__file__).resolve().parents[1]
    expected = subprocess.check_output(
        [sys.executable, "-c", "import cloneparity; print(cloneparity.__version__)"],
        cwd=root, text=True).strip()
    artifacts = sorted((root / "dist").glob("*.whl")) + sorted((root / "dist").glob("*.tar.gz"))
    if len(artifacts) != 2 or not any(p.suffix == ".whl" for p in artifacts):
        raise SystemExit("Expected one wheel and one source distribution; build into a clean dist/")
    for artifact in artifacts:
        with tempfile.TemporaryDirectory(prefix="cp-package-smoke-") as directory:
            work = Path(directory)
            envdir = work / "venv"
            venv.EnvBuilder(with_pip=True).create(envdir)
            bin_dir = envdir / ("Scripts" if os.name == "nt" else "bin")
            python = bin_dir / ("python.exe" if os.name == "nt" else "python")
            cli = bin_dir / ("cloneparity.exe" if os.name == "nt" else "cloneparity")
            env = dict(os.environ)
            env.pop("PYTHONPATH", None)
            env.pop("PYTHONHOME", None)
            env["PYTHONNOUSERSITE"] = "1"
            subprocess.check_call([str(python), "-m", "pip", "install", "--no-deps", str(artifact)],
                                  cwd=work, env=env)
            actual = subprocess.check_output([str(cli), "--version"], cwd=work, env=env, text=True).strip()
            if actual != "cloneparity " + expected:
                raise RuntimeError("installed version mismatch: " + actual)
            for name in ("prove", "guardian", "verify-patch", "repair-missing", "battle",
                         "assure", "hunt", "perf", "infer", "mcp", "commit-gate", "coverage-plan"):
                subprocess.check_call([str(cli), name, "--help"], cwd=work, env=env,
                                      stdout=subprocess.DEVNULL)
            subprocess.check_call([str(python), "-c",
                                   "import cloneparity.advanced, cloneparity.proof, cloneparity.assurance, "
                                   "cloneparity.proof_cache, cloneparity.infer_workflow, cloneparity.harness_audit, "
                                   "cloneparity.commit_gate, cloneparity.attestation, cloneparity.oci_executor, "
                                   "cloneparity.ci_policy"],
                                  cwd=work, env=env)
            print("PASS:", artifact.name, actual, flush=True)


if __name__ == "__main__":
    main()
