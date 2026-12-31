#!/usr/bin/env python3
"""Determine which CI jobs need to run for the current GitHub event.

Outputs boolean scope flags to GITHUB_OUTPUT so heavy macOS jobs can be
skipped when a change only affects unrelated parts of the repository (for
example, documentation-only edits), while still letting lightweight Linux gate
jobs report required status checks on pull requests.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Iterable

_ZERO_SHA = "0" * 40
_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")

_IGNORED_PATHS = frozenset({
    ".markdownlint.jsonc",
    "LICENSE",
    ".gitignore",
    "gui/.gitignore",
    ".github/dependabot.yml",
    ".github/workflows/bench.yml",
    ".github/workflows/build.yml",
    ".github/workflows/pre-release.yml",
    ".github/workflows/release.yml",
    ".github/workflows/update-tap.yml",
})

_FORMAT_ONLY_PATHS = frozenset({
    ".clang-format",
    ".github/scripts/clang-format-diff.py",
})

_SHARED_ABI_BUILD_PATHS = frozenset({
    "CMakeLists.txt",
    "src/CMakeLists.txt",
    "src/version.cc.in",
    "include/tethernet/version.h",
    "third_party/CMakeLists.txt",
})

_SHARED_ABI_PREFIXES = (
    "cmake/",
    "include/tethernet/common/",
    "src/common/",
    "include/tethernet/net/",
    "src/net/",
)

_CORE_LIB_PREFIXES = (
    "include/tethernet/rndis/",
    "src/rndis/",
    "include/tethernet/usb/",
    "src/usb/",
    "include/tethernet/core/",
    "src/core/",
    "include/tethernet/capi/",
    "src/capi/",
)

_ABI_TEST_PATHS = frozenset({
    "tests/CMakeLists.txt",
    "tests/test_main.cc",
    "tests/test_net_link.cc",
})


@dataclass
class Scope:
  """Boolean activation flags for CI workflow jobs."""

  cpp: bool = False
  sanitizers: bool = False
  abi: bool = False
  gui: bool = False
  clang_format: bool = False
  clang_tidy: bool = False
  codeql: bool = False

  @classmethod
  def all_enabled(cls) -> Scope:
    return cls(
        cpp=True,
        sanitizers=True,
        abi=True,
        gui=True,
        clang_format=True,
        clang_tidy=True,
        codeql=True,
    )

  def merge(self, other: Scope) -> None:
    self.cpp = self.cpp or other.cpp
    self.sanitizers = self.sanitizers or other.sanitizers
    self.abi = self.abi or other.abi
    self.gui = self.gui or other.gui
    self.clang_format = self.clang_format or other.clang_format
    self.clang_tidy = self.clang_tidy or other.clang_tidy
    self.codeql = self.codeql or other.codeql


def classify_path(raw_path: str) -> Scope:
  """Classify a single repository-relative file path into affected CI scopes."""
  path = raw_path
  while path.startswith("./"):
    path = path[2:]
  is_cpp_source = path.endswith((".cc", ".h"))

  if path == ".github/scripts/ci-scope.py":
    return Scope.all_enabled()
  if path == ".github/workflows/tests.yml":
    return Scope(cpp=True, sanitizers=True, abi=True, gui=True)
  if path == ".github/workflows/lint.yml":
    return Scope(clang_format=True, clang_tidy=True)
  if path == ".github/workflows/codeql.yml":
    return Scope(codeql=True)

  if (
      path.endswith(".md")
      or path.startswith(("docs/", ".github/actions/"))
      or path in _IGNORED_PATHS
  ):
    return Scope()

  if path in _FORMAT_ONLY_PATHS:
    return Scope(clang_format=True)
  if path == ".clang-tidy" or path.endswith("/.clang-tidy"):
    return Scope(clang_tidy=True)

  if path in _SHARED_ABI_BUILD_PATHS or path.startswith(_SHARED_ABI_PREFIXES):
    return Scope(
        cpp=True,
        sanitizers=True,
        abi=True,
        gui=True,
        clang_format=is_cpp_source,
        clang_tidy=True,
        codeql=True,
    )

  if path.startswith("third_party/doctest/"):
    return Scope(cpp=True, sanitizers=True, abi=True, clang_tidy=True)
  if path.startswith("third_party/"):
    return Scope(
        cpp=True,
        sanitizers=True,
        abi=True,
        gui=True,
        clang_tidy=True,
        codeql=True,
    )

  if path.startswith(_CORE_LIB_PREFIXES):
    return Scope(
        cpp=True,
        sanitizers=True,
        gui=True,
        clang_format=is_cpp_source,
        clang_tidy=True,
        codeql=True,
    )

  if path.startswith("src/app/"):
    return Scope(
        cpp=True,
        clang_format=is_cpp_source,
        clang_tidy=True,
        codeql=True,
    )

  if path.startswith("tests/"):
    return Scope(
        cpp=True,
        sanitizers=True,
        abi=(path in _ABI_TEST_PATHS),
        clang_format=is_cpp_source,
        clang_tidy=True,
    )

  if path.startswith("benchmarks/"):
    return Scope(
        cpp=True,
        clang_format=is_cpp_source,
        clang_tidy=True,
        codeql=True,
    )

  if path.startswith("gui/"):
    return Scope(
        gui=True,
        clang_format=is_cpp_source,
        clang_tidy=is_cpp_source,
    )

  # Fail-open for unrecognized paths so newly added top-level sources/build
  # files are never skipped silently.
  return Scope.all_enabled()


def classify_paths(paths: Iterable[str]) -> Scope:
  """Aggregate scopes across all changed paths."""
  total = Scope()
  for path in paths:
    total.merge(classify_path(path))
  return total


def _run_git(args: list[str]) -> subprocess.CompletedProcess[bytes]:
  return subprocess.run(
      ["git", *args],
      check=False,
      stdout=subprocess.PIPE,
      stderr=subprocess.PIPE,
  )


def _is_valid_sha(sha: str) -> bool:
  return bool(_HEX_SHA_RE.match(sha)) and sha != _ZERO_SHA


def _ensure_commit(sha: str) -> bool:
  if not _is_valid_sha(sha):
    return False
  check = _run_git(["cat-file", "-e", f"{sha}^{{commit}}"])
  if check.returncode == 0:
    return True
  fetch = _run_git(["fetch", "--no-tags", "--quiet", "origin", sha])
  if fetch.returncode != 0:
    return False
  return _run_git(["cat-file", "-e", f"{sha}^{{commit}}"]).returncode == 0


def _git_changed_files(base: str, head: str) -> list[str] | None:
  diff = _run_git(["diff", "--no-renames", "--name-only", "-z", base, head])
  if diff.returncode != 0:
    return None
  raw = diff.stdout.decode("utf-8", errors="replace")
  return [entry for entry in raw.split("\0") if entry]


def resolve_changed_files() -> tuple[list[str] | None, str]:
  """Return (changed_paths, reason); changed_paths is None when all jobs must run."""
  event = os.environ.get("GITHUB_EVENT_NAME", "")
  if event in ("schedule", "workflow_dispatch"):
    return None, f"event:{event}"

  if event == "pull_request":
    base = os.environ.get("PR_BASE_SHA", "").strip()
    head = os.environ.get("PR_HEAD_SHA", "").strip()
    if not (_ensure_commit(base) and _ensure_commit(head)):
      return None, "fallback:unreachable_pr_commits"
    mb = _run_git(["merge-base", base, head])
    if mb.returncode != 0:
      return None, "fallback:no_merge_base"
    merge_base = mb.stdout.decode("utf-8", errors="strict").strip()
    files = _git_changed_files(merge_base, head)
    if files is None:
      return None, "fallback:pr_diff_failed"
    return files, f"pull_request:{len(files)}_files"

  if event == "push":
    before = os.environ.get("PUSH_BEFORE_SHA", "").strip()
    after = os.environ.get("GITHUB_SHA", "").strip()
    if not (_ensure_commit(before) and _ensure_commit(after)):
      return None, "fallback:initial_or_unreachable_push"
    files = _git_changed_files(before, after)
    if files is None:
      return None, "fallback:push_diff_failed"
    return files, f"push:{len(files)}_files"

  return None, f"fallback:event:{event or 'unknown'}"


def _write_outputs(scope: Scope, reason: str) -> None:
  output_path = os.environ.get("GITHUB_OUTPUT")
  lines = [f"{k}={'true' if v else 'false'}" for k, v in asdict(scope).items()]
  lines.append(f"reason={reason}")
  payload = "\n".join(lines) + "\n"
  if output_path:
    with open(output_path, "a", encoding="utf-8") as fh:
      fh.write(payload)
  else:
    sys.stdout.write(payload)


_WORKFLOW_SUMMARY_KEYS = {
    "tests": ("cpp", "sanitizers", "abi", "gui"),
    "lint": ("clang_format", "clang_tidy"),
    "codeql": ("codeql",),
}


def _write_summary(
    workflow: str,
    scope: Scope,
    files: list[str] | None,
    reason: str,
) -> None:
  scope_dict = asdict(scope)
  keys = _WORKFLOW_SUMMARY_KEYS.get(workflow, tuple(scope_dict.keys()))
  lines = [
      f"### CI scope ({workflow})",
      "",
      f"- Reason: `{reason}`",
      "- Active flags: "
      + ", ".join(f"`{k}={str(scope_dict[k]).lower()}`" for k in keys),
  ]
  if files is not None:
    preview = files[:50]
    lines.append(f"- Changed files ({len(files)}):")
    for path in preview:
      lines.append(f"  - `{path}`")
    if len(files) > len(preview):
      lines.append(f"  - ... and {len(files) - len(preview)} more")
  summary_text = "\n".join(lines) + "\n"

  sys.stderr.write(summary_text)
  summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
  if summary_path:
    with open(summary_path, "a", encoding="utf-8") as fh:
      fh.write(summary_text)


def main() -> int:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument(
      "--workflow",
      default="ci",
      help="Workflow label for the step summary.",
  )
  args = parser.parse_args()

  files, reason = resolve_changed_files()
  scope = Scope.all_enabled() if files is None else classify_paths(files)
  _write_outputs(scope, reason)
  _write_summary(args.workflow, scope, files, reason)
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
