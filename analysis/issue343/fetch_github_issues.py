"""Issue #343 — READ-ONLY fetch of GitHub issue bodies (330, 343 and refs)."""
import json
import os
import subprocess
import urllib.request
from pathlib import Path

API = "https://api.github.com"
REPO = "eignat88/trad_bot"


def github_token() -> str:
    tmp = Path(os.environ.get("TEMP", "."))
    legacy = Path(r"C:\Users\ignatchenko\AppData\Local\Temp")
    here = Path(__file__).resolve().parents[2] / "var" / "ci"
    for base in (tmp, legacy, here):
        for name in ("dsh_gh_token_276", "dsh_gh_token_287"):
            p = base / name
            if p.exists():
                tok = p.read_text(encoding="utf-8").strip()
                if tok:
                    return tok
    out = subprocess.run(
        ["git", "credential", "fill"],
        input=b"protocol=https\nhost=github.com\n\n",
        capture_output=True, check=True,
    ).stdout.decode()
    for line in out.splitlines():
        if line.startswith("password="):
            return line[len("password="):]
    raise SystemExit("no github token available")


def get(path: str, token: str) -> dict:
    req = urllib.request.Request(
        API + path,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "User-Agent": "trad-bot-research",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def main() -> None:
    token = github_token()
    out_dir = Path(__file__).parent
    for n in (330, 343):
        try:
            data = get(f"/repos/{REPO}/issues/{n}", token)
        except Exception as exc:  # noqa: BLE001
            print(f"issue {n}: ERROR {exc}")
            continue
        body = data.get("body") or ""
        (out_dir / f"issue{n}_body.md").write_text(
            f"# ISSUE #{n}: {data.get('title')}\n\n{body}\n", encoding="utf-8"
        )
        print(f"issue {n}: {data.get('title')!r} — body {len(body)} chars saved")


if __name__ == "__main__":
    main()
