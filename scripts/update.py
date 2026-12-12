"""Fast-forward a clean checkout before update.bat starts the new installer."""

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def update():
    if not (ROOT / ".git").exists():
        sys.exit("This is not a Git checkout. Download a new ZIP or clone the repository.")
    if git("branch", "--show-current") != "main":
        sys.exit("Switch to main before running update.bat.")
    origin = git("config", "--get", "remote.origin.url").lower().removesuffix(".git")
    if origin not in ("https://github.com/mattiaburati/maya-mcp",
                      "git@github.com:mattiaburati/maya-mcp",
                      "ssh://git@github.com/mattiaburati/maya-mcp"):
        sys.exit("Expected origin to point to github.com/mattiaburati/maya-mcp.")
    changes = git("status", "--porcelain", "--untracked-files=normal")
    if changes:
        sys.exit(f"Review local changes before updating. Run git status for details.\n{changes}")

    git("fetch", "--no-tags", "origin", "refs/heads/main")
    target = git("rev-parse", "FETCH_HEAD")
    if git("merge-base", "HEAD", target) != git("rev-parse", "HEAD"):
        sys.exit("Local commits prevent a fast-forward. Review the branch in Git.")
    print(git("merge", "--ff-only", "--no-autostash", target))


if __name__ == "__main__":
    try:
        update()
    except FileNotFoundError:
        sys.exit("Git was not found. Install Git for Windows and reopen update.bat.")
    except subprocess.CalledProcessError as error:
        sys.exit(f"Update stopped. Git {error.cmd[1]} failed with exit code {error.returncode}.")
