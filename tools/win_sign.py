#!/usr/bin/env python3
"""Sign dopeIPTV's own Windows files in Solecraft AB's name.

    python -I -S tools/win_sign.py bundle dist/dopeiptv     # before the build manifest
    python -I -S tools/win_sign.py file setup.exe [...]     # the installer, its uninstaller

Microsoft Artifact Signing holds the key; nothing that signs is kept with the
repository or the build. The job proves who it is with GitHub's own short-lived
identity token (release.yml's environment ``windows-signing`` alone is let in),
which is exchanged for an hour's access token, and jsign - a build input listed
by its SHA-256, run with Java - has the service sign each file's digest. The
certificates live a few days, so every signature carries a timestamp: a signed
file stays valid long after, also if the service is given up.

bundle signs what this project built and nothing else (``OWN``): Python, Qt
and the other libraries keep their makers' signatures or their lack of one.
On Windows every file is then asked of Windows itself
(packaging/windows/check_signed.ps1). Anything missing or refused ends the
build: no half-signed package. docs/MAINTAINING.md, "Windows signing".
"""
from __future__ import annotations

import argparse
import fnmatch
import glob
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Identifiers, not secrets: they open nothing without this repository's own
# identity token, from the environment the service trusts.
TENANT = "17eefce6-682a-4714-8bd8-71cec4db47d4"
CLIENT = "3991fb8b-e0a5-428f-9fef-8f9410d9672b"
ENDPOINT = "neu.codesigning.azure.net"
PROFILE = "solecraft/solecraft-public"
TIMESTAMP = "http://timestamp.acs.microsoft.com"     # its answer is itself signed (RFC 3161)

#: What this project builds, by file name; the first two are in every bundle.
REQUIRED = ("dopeiptv.exe", "dopeplayer.dll")
OWN = (*REQUIRED, "dopeiptv-wg.exe", "whisper-cli.exe", "whisper.dll", "ggml.dll", "ggml-*.dll")

WAITS = (10.0, 30.0, 60.0)
TOKEN_VAR = "DOPEIPTV_SIGN_TOKEN"
#: Never handed to a program this starts.
IDENTITY_VARS = ("ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN")


class Failed(Exception):
    """Something that ends the build, said without a token in it."""


def own_files(folder: str) -> list[str]:
    """The files of the bundle in *folder* that this project built."""
    found = []
    for base, _dirs, names in os.walk(folder):
        found += [os.path.join(base, n) for n in names
                  if any(fnmatch.fnmatchcase(n.lower(), p) for p in OWN)]
    have = {os.path.basename(p).lower() for p in found}
    gone = [n for n in REQUIRED if n not in have]
    if gone:
        raise Failed(f"not in {folder}: {', '.join(gone)}")
    return sorted(found)


def _json(req: urllib.request.Request, what: str) -> dict:
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            got = json.loads(r.read(1 << 20))
    except urllib.error.HTTPError as e:
        try:
            said = str(json.loads(e.read(1 << 16)).get("error_description") or "").splitlines()[0]
        except (ValueError, AttributeError, IndexError, OSError):
            said = ""
        raise Failed(f"{what}: HTTP {e.code} {said[:400]}".rstrip()) from None
    except (OSError, ValueError) as e:
        raise Failed(f"{what}: {type(e).__name__}") from None
    if not isinstance(got, dict):
        raise Failed(f"{what}: not the answer expected")
    return got


def access_token() -> str:
    """An hour's access to the signing service, for GitHub's word on which
    repository and environment this job is."""
    url, bearer = (os.environ.get(v, "") for v in IDENTITY_VARS)
    if not url.startswith("https://") or not bearer:
        raise Failed("no GitHub identity in this job (permissions: id-token: write)")
    url += "&audience=" + urllib.parse.quote("api://AzureADTokenExchange", safe="")
    who = _json(urllib.request.Request(url, headers={"Authorization": f"bearer {bearer}"}),
                "GitHub's identity token").get("value")
    form = urllib.parse.urlencode({
        "client_id": CLIENT, "grant_type": "client_credentials",
        "scope": "https://codesigning.azure.net/.default",
        "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
        "client_assertion": str(who or "")}).encode()
    token = _json(urllib.request.Request(
        f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token", data=form),
        "Microsoft's sign-in").get("access_token")
    if not token:
        raise Failed("Microsoft's sign-in gave no access token")
    return str(token)


def java() -> str:
    homes = [v for k, v in sorted(os.environ.items(), reverse=True) if k.startswith("JAVA_HOME") and v]
    for folder in homes:
        for name in ("java.exe", "java"):
            path = os.path.join(folder, "bin", name)
            if os.path.isfile(path):
                return path
    found = shutil.which("java")
    if not found:
        raise Failed("no Java on this computer: jsign needs it")
    return found


def command(java_path: str, jar: str, files: list[str]) -> list[str]:
    """jsign's command line. The token goes by the environment: every
    program on the computer can read an argument list."""
    return [java_path, "-jar", jar, "sign", "--storetype", "TRUSTEDSIGNING", "--keystore", ENDPOINT,
            "--storepass", f"env:{TOKEN_VAR}", "--alias", PROFILE, "--alg", "SHA-256",
            "--tsaurl", TIMESTAMP, "--tsmode", "RFC3161", "--tsretries", "5", "--tsretrywait", "10",
            "--name", "dopeIPTV", "--url", "https://dopeiptv.org/",
            "--replace",       # tried again, a file never carries two signatures
            *files]


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in (*IDENTITY_VARS, "DOPEIPTV_BUILD_KEY")}


def _try_sign(jar: str, files: list[str]) -> None:
    token = access_token()
    proc = subprocess.run(command(java(), jar, files), env={**_clean_env(), TOKEN_VAR: token},
                          stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          errors="replace", timeout=900, check=False)
    said = (proc.stdout + proc.stderr).replace(token, "***").strip()
    print(said, flush=True)
    if proc.returncode != 0:
        raise Failed(f"jsign ended with {proc.returncode}")


def check(files: list[str]) -> None:
    """Windows' own word on each file; elsewhere there is none to ask."""
    if sys.platform != "win32":
        return
    script = os.path.join(ROOT, "packaging", "windows", "check_signed.ps1")
    shell = shutil.which("pwsh") or "powershell.exe"
    proc = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                           "-File", script, *files], env=_clean_env(), stdin=subprocess.DEVNULL,
                          timeout=300, check=False)
    if proc.returncode != 0:
        raise Failed("Windows does not accept every signature")


def sign(files: list[str]) -> None:
    jar = os.environ.get("JSIGN_JAR", "")
    if not os.path.isfile(jar):
        raise Failed("JSIGN_JAR names no file (tools/build_inputs.py fetch jsign)")
    for wait in (*WAITS, None):
        try:
            _try_sign(jar, files)
            break
        except (Failed, subprocess.TimeoutExpired) as e:
            why = str(e) if isinstance(e, Failed) else "jsign did not end"
            if wait is None:
                raise Failed(why) from None
            print(f"{why}; again in {wait:.0f} s", flush=True)
            time.sleep(wait)
    check(files)
    print(f"signed and timestamped: {len(files)} files", flush=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("bundle", help="this project's own files in a PyInstaller folder").add_argument("folder")
    sub.add_parser("file", help="the files named").add_argument("files", nargs="+")
    a = p.parse_args(argv)
    try:
        if a.cmd == "bundle":
            sign(own_files(a.folder))
        else:
            files = [f for given in a.files for f in (glob.glob(given) or [given])]
            gone = [f for f in files if not os.path.isfile(f)]
            if gone:
                raise Failed(f"no such file: {', '.join(gone)}")
            sign(files)
    except Failed as e:
        print(f"::error::Windows signing: {e}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
