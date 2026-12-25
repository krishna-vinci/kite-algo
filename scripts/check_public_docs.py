"""Check local links in the public reading path and flag PRs that need a docs review."""

import argparse
import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
PAGES = (
    "README.md", "CONTRIBUTING.md", "frontend-next/README.md", "sdk/python/README.md",
    "documents/README.md", "documents/getting-started.md", "documents/development.md",
    "documents/platform-overview.md", "documents/codebase-map.md", "documents/algo-worker-sdk-guide.md",
    "documents/code-strategies.md", "documents/archive/README.md",
    ".agents/skills/kite-algo-docs/SKILL.md",
)
LINK = re.compile(r"\]\(([^\s)]+(?:\([^)]*\)[^\s)]*)*)\)")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).splitlines()


@lru_cache(maxsize=None)
def anchors(path):
    """GitHub-style links for the ATX headings used in these guides."""
    result = set()
    fenced = False
    for line in path.read_text(encoding="utf8").splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        match = re.match(r"^#{1,6} +(.+)", line)
        if fenced or not match:
            continue
        title = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", match.group(1))
        slug = re.sub(r"[^\w -]", "", title.strip().lower()).replace(" ", "-")
        name = slug
        index = 0
        while name in result:
            index += 1
            name = f"{slug}-{index}"
        result.add(name)
    return result


def check():
    files = set(git("ls-files"))
    paths = files | {str(p) for name in files for p in Path(name).parents}
    pages = set(PAGES) | {p for p in files if p.startswith("documents/guides/") and p.endswith(".md")}
    errors = []
    for page in sorted(pages):
        if page not in files or not (ROOT / page).is_file():
            errors.append(f"{page} is missing from the public docs")
            continue
        fenced = False
        for n, line in enumerate((ROOT / page).read_text(encoding="utf8").splitlines(), 1):
            if line.lstrip().startswith(("```", "~~~")):
                fenced = not fenced
            if fenced:
                continue
            for href in LINK.findall(line):
                url = urlsplit(href)
                if url.scheme in ("http", "https", "mailto") or not (url.path or url.fragment):
                    continue
                path = os.path.normpath(Path(page).parent / unquote(url.path)) if url.path else page
                if path not in paths or not (ROOT / path).exists():
                    errors.append(f"{page}:{n} missing local target {href}")
                elif url.fragment and path.endswith(".md") and unquote(url.fragment) not in anchors(ROOT / path):
                    errors.append(f"{page}:{n} missing heading {href}")
    print(f"Checked {len(pages)} public pages against tracked paths.")
    return errors


def review(base):
    changed = git("diff", "--name-only", f"{base}...HEAD")
    areas = {
        "backend/": "API, permissions, data limits and operator runbooks",
        "frontend-next/": "screen labels, user guides and navigation",
        "sdk/": "SDK guide, starter examples and packaged skills",
        "market-runtime/": "market coverage, freshness and streaming",
        "mcp/": "tool access, inputs and usage",
        "compose": "self-hosting, upgrades and rollback",
    }
    topics = {topic for prefix, topic in areas.items() if any(
        p.startswith(prefix) and not p.endswith((".md", ".test.ts", ".test.tsx", "_test.go"))
        for p in changed
    )}
    if not topics:
        return
    report = "### Documentation review\n\n" + "".join(f"- {topic}\n" for topic in sorted(topics))
    if not any(p.endswith(".md") for p in changed):
        report += "\nNo Markdown changed. Explain any internal-only change in the PR or update the affected guide.\n"
        print("::warning::Check whether this change affects the public documentation.")
    print(report)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as out:
            out.write(report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="Compare a PR with this commit and suggest guides to review")
    args = parser.parse_args()
    if args.base:
        review(args.base)
    issues = check()
    for issue in issues:
        print(issue)
    raise SystemExit(bool(issues))
