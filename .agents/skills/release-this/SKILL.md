---
name: release-this
description: Prepare, build, publish and verify an EmpRemote GitHub release when asked to release this project. Use only the requested stages for a partial release task.
---

# Release This

Run from the repository root in Windows PowerShell 7. Keep Qt tests offscreen. Building and verifying the packages does not require running the installer or interacting with the desktop.

## Prepare the release

Before any GitHub access, follow the GitHub identity instructions in `AGENTS.md` in every checkout. Run `gh auth switch --hostname github.com --user mr-szgz` and confirm `gh api user --jq .login` returns `mr-szgz`. Verify both Git identities before the release commit and annotated tag. A local clone does not inherit repository-local Git configuration.

1. Review `git status -sb`, the staged and unstaged diffs, `git remote -v`, `git ls-remote --tags origin`, `gh repo view`, and `gh release list`. The updater looks for stable numeric tags on `mr-szgz/EmpRemote`. Check commits since the last release and include only intended public changes.
2. Use Keep a Changelog conventions. Add missing user-facing changes under Unreleased, move them into a dated `## [X.Y.Z] - YYYY-MM-DD` section directly below it and leave Unreleased empty. Use the requested version or choose the next SemVer from the changes. Preserve previous sections. Never reuse a published version.
3. Read the first dated version and sync project metadata. Run each command separately and stop on any failure.

```powershell
$v = (Select-String -Path CHANGELOG.md -Pattern '^## \[(\d+\.\d+\.\d+)\] - ' | Select-Object -First 1).Matches[0].Groups[1].Value
uv version $v
uv lock --check
$env:QT_QPA_PLATFORM = 'offscreen'
uv run --locked ruff check
uv run --locked ruff format --check
uv run --locked pytest -q
```

Review and stage the release files explicitly, including CHANGELOG.md, pyproject.toml and uv.lock. Run `git diff --cached --check`, commit, and confirm a clean release tree on main. Keep build and dist out of Git.

## Build and publish

The Windows build uses Inno Setup 6 at `%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe`. The verifier checks versions, hashes, archives and packaged source, then writes the latest changelog section to build/release-notes.md.

```powershell
uv run --locked python packaging/build.py
uv run --locked python .agents/skills/release-this/scripts/verify_build.py
Get-Content build/release-notes.md
$exe = "dist/installer/EmpRemote-Windows-x64-Setup-$v.exe"
$pyz = "dist/installer/EmpRemote-Setup-$v.pyz"
(Get-Item $exe).VersionInfo.FileVersion
```

Confirm the EXE version is `X.Y.Z.0` and review the notes. For an authorized publication, tag the tested commit and upload exactly these four files. Their names are required by src/empremote/updates.py.

```powershell
git tag -a "v$v" -m "EmpRemote $v"
git -c credential.helper= -c 'credential.helper=!gh auth git-credential' push -u origin main
git -c credential.helper= -c 'credential.helper=!gh auth git-credential' push origin "refs/tags/v$v"
gh release create "v$v" $exe "$exe.sha256" $pyz "$pyz.sha256" --verify-tag --latest --title "EmpRemote $v" --notes-file build/release-notes.md
```

If publication is interrupted, inspect the remote branch, tag and release state before any further mutation. Never force-push, move tags or overwrite existing assets.

## Verify

Check `gh api repos/mr-szgz/EmpRemote/releases/latest` for the expected stable tag, four uploaded assets and matching SHA-256 digests. Download with `gh release download "v$v" --dir <fresh-directory-under-build>` and compare all four files with their local hashes. Check that the app's `check_release` discovers the release using the previous version. Distinguish GitHub CLI verification from any direct updater download test. Report the release and Windows download links, commit, checks, and any limitations.
