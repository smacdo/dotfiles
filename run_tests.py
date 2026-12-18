#!/usr/bin/env python3
"""
This script performs testing for the dotfiles repository.
"""

import argparse
import logging
import re
import shutil
import subprocess
import sys
import unittest

from pathlib import Path

from _pydotlib.cli import ColoredLogFormatter
from _pydotlib.integration_checks import (
    BACKUP_SENTINEL,
    BOOTSTRAP_CHECKS,
    Check,
    ExecFn,
    build_native_checks,
)

RUNTIME_AUTO = "auto"
RUNTIME_CHOICES = (RUNTIME_AUTO, "podman", "docker")

# Cold-cache image builds take a few minutes on debian/ubuntu/fedora. 10 min
# is generous headroom; if exceeded, the build daemon is likely wedged.
BUILD_TIMEOUT_SECS = 600
# Full bootstrap.py budget. First-run downloads (plug.vim, powerlevel10k) and
# package-manager passes take ~10-20s; 30s covers both first run and the
# idempotent re-run that follows it.
BOOTSTRAP_TIMEOUT_SECS = 30
# Per-check budget. The slowest legitimate check today is the script-wrap zsh
# at ~1s; 15s catches hangs (e.g. an interactive prompt firing on a shell
# whose init misbehaved) without false positives.
CHECK_TIMEOUT_SECS = 15
# Per-script budget for a bin/ script's own --run-tests suite. Generous for
# subprocess spawn plus a small unittest run; catches a hung or stdin-blocked
# self-test without wedging the whole runner.
BIN_TEST_TIMEOUT_SECS = 60


def detect_runtime(preferred: str | None = None) -> str:
    """Resolve a usable container runtime.

    If `preferred` is given (and is not "auto"), require that exact runtime
    to be on PATH or raise. Otherwise probe "podman" then "docker" in order.
    Podman is preferred in auto-detect because it is rootless by default.
    """
    if preferred and preferred != RUNTIME_AUTO:
        if shutil.which(preferred):
            return preferred
        raise SystemExit(f"requested runtime {preferred!r} not on PATH")

    for name in ("podman", "docker"):
        if shutil.which(name):
            return name
    raise SystemExit("no container runtime found (need podman or docker on PATH)")


def check_runtime(runtime: str) -> bool:
    """Verify the runtime can actually talk to its backend."""
    result = subprocess.run(
        [runtime, "version"], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        logging.error(
            f"{runtime} version failed (exit {result.returncode}): {result.stderr.strip()}"
        )
        return False
    return True


def format_image_name(flavor: str) -> str:
    return f"dotfiles_{flavor}"


def format_container_name(flavor: str) -> str:
    return f"dotfiles-test-{flavor}"


def discover_flavors(repo_root: Path) -> list[str]:
    """Return distro flavors discovered from tests/docker/Dockerfile.<flavor>."""
    flavors: list[str] = []
    tests_root = repo_root / "tests" / "docker"
    if not tests_root.is_dir():
        return flavors
    for df in sorted(tests_root.glob("Dockerfile.*")):
        flavor = df.suffix.lstrip(".")
        if flavor:
            flavors.append(flavor)
    return flavors


def _as_text(output: str | bytes | None) -> str:
    """Normalize captured subprocess output to str.

    `subprocess.TimeoutExpired` carries captured output as bytes even when the
    call used `text=True`.
    """
    if output is None:
        return ""
    if isinstance(output, bytes):
        return output.decode(errors="replace")
    return output


def _log_subprocess_failure(
    header: str, stdout: str | bytes | None, stderr: str | bytes | None
) -> None:
    """Log a single ERROR record with header and any stdout/stderr collated together."""
    stdout = _as_text(stdout)
    stderr = _as_text(stderr)
    parts = [header]
    if stdout:
        parts.append(f"stdout:\n{stdout.rstrip()}")
    if stderr:
        parts.append(f"stderr:\n{stderr.rstrip()}")
    logging.error("\n".join(parts))


def build_image(runtime: str, repo_root: Path, flavor: str) -> bool:
    """Build the container image for `flavor`. Returns False on failure."""
    dockerfile_path = repo_root / "tests" / "docker" / f"Dockerfile.{flavor}"
    if not dockerfile_path.exists():
        logging.error(f"Dockerfile {dockerfile_path} does not exist")
        return False

    image_name = format_image_name(flavor)
    try:
        result = subprocess.run(
            [runtime, "build", "-f", str(dockerfile_path), "-t", image_name, str(repo_root)],
            capture_output=True,
            text=True,
            check=False,
            timeout=BUILD_TIMEOUT_SECS,
        )
    except subprocess.TimeoutExpired as e:
        _log_subprocess_failure(
            f"{runtime} build for {image_name} timed out after {BUILD_TIMEOUT_SECS}s",
            e.stdout,
            e.stderr,
        )
        return False
    if result.returncode != 0:
        _log_subprocess_failure(
            f"{runtime} build failed for {image_name} (exit {result.returncode})",
            result.stdout,
            result.stderr,
        )
        return False
    return True


def remove_container(runtime: str, container_name: str) -> None:
    """Force-remove a container if it exists. Never raises."""
    subprocess.run(
        [runtime, "rm", "-f", container_name],
        capture_output=True,
        text=True,
        check=False,
    )


def run_exec(
    runtime: str,
    container_name: str,
    cmd: list[str],
    *,
    timeout: float,
    label: str,
) -> bool:
    """Run `<runtime> exec` and log output on failure. Returns False on failure/timeout."""
    logging.info(f"  → {label}")
    full_cmd = [runtime, "exec", container_name, *cmd]
    try:
        result = subprocess.run(
            full_cmd, capture_output=True, text=True, check=False, timeout=timeout
        )
    except subprocess.TimeoutExpired as e:
        # With text=True, e.stdout/e.stderr are str | None — no bytes decode needed.
        _log_subprocess_failure(
            f"{label} timed out after {timeout}s in {container_name}",
            e.stdout,
            e.stderr,
        )
        return False

    if result.returncode != 0:
        _log_subprocess_failure(
            f"{label} failed (exit {result.returncode}) in {container_name}",
            result.stdout,
            result.stderr,
        )
        return False
    return True


def run_container_test(runtime: str, repo_root: Path, flavor: str) -> bool:
    """Build the image, start a container, run bootstrap then verify; always clean up."""
    if not build_image(runtime, repo_root, flavor):
        return False

    container_name = format_container_name(flavor)
    image_name = format_image_name(flavor)
    logging.info(f"Running {flavor} in {container_name} via {runtime}")

    # Defensive: nuke any stale container from a previous crashed run before starting.
    remove_container(runtime, container_name)

    create = subprocess.run(
        [
            runtime,
            "run",
            "-d",
            "--name",
            container_name,
            "-v",
            f"{repo_root}:/home/testuser/.dotfiles:ro",
            image_name,
            "sleep",
            "infinity",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if create.returncode != 0:
        _log_subprocess_failure(
            f"{runtime} run failed for {container_name} (exit {create.returncode})",
            create.stdout,
            create.stderr,
        )
        return False

    try:
        dry_run_cmd = [
            "bash",
            "-c",
            (
                "cd /home/testuser/.dotfiles && "
                "python3 bootstrap.py -v --dry-run "
                "--git-name 'Testy McTestFace' "
                "--git-email 'testy@test.com' "
                "--weather-location 'Seattle' "
                "< /dev/null"
            ),
        ]
        if not run_exec(
            runtime,
            container_name,
            dry_run_cmd,
            timeout=BOOTSTRAP_TIMEOUT_SECS,
            label="bootstrap.py --dry-run",
        ):
            return False

        dry_run_check_cmd = [
            "bash",
            "-c",
            (
                "test -z \"$(find /home/testuser -mindepth 1 "
                "-path /home/testuser/.dotfiles -prune -o -print -quit)\""
            ),
        ]
        if not run_exec(
            runtime,
            container_name,
            dry_run_check_cmd,
            timeout=10,
            label="bootstrap.py --dry-run leaves home unchanged",
        ):
            return False

        # Seed pre-existing user files for the backup-preservation and
        # per-machine override checks in BOOTSTRAP_CHECKS.
        seed_cmd = [
            "bash",
            "-c",
            (
                "mkdir -p /home/testuser/.config/dotfiles && "
                f"echo '{BACKUP_SENTINEL}' > /home/testuser/.bashrc && "
                "ln -s /home/testuser/.dotfiles/.zshrc /home/testuser/.zshrc && "
                "echo 'export DOTFILES_TEST_OVERRIDE=loaded' > "
                "/home/testuser/.config/dotfiles/my_shell_profile.sh"
            ),
        ]
        if not run_exec(
            runtime,
            container_name,
            seed_cmd,
            timeout=10,
            label="seed pre-bootstrap user files",
        ):
            return False

        # Seed the pre-stub layout: ~/.gitconfig as a symlink into the repo and
        # a legacy ~/.my_gitconfig. Bootstrap must replace the symlink with a
        # stub and fold the legacy file in (checked via LEGACY_GITCONFIG_SENTINEL).
        # The repo mount is read-only, so a write-through bug fails loudly.
        if not run_exec(
            runtime,
            container_name,
            [
                "bash",
                "-c",
                "ln -s /home/testuser/.dotfiles/.gitconfig /home/testuser/.gitconfig && "
                "printf '[user]\\n\\tname = Old Name\\n[dotfilestest]\\n\\tmigrated = yes\\n' "
                "> /home/testuser/.my_gitconfig",
            ],
            timeout=10,
            label="seed pre-bootstrap ~/.gitconfig symlink and ~/.my_gitconfig (upgrade test)",
        ):
            return False

        bootstrap_cmd = [
            "bash",
            "-c",
            (
                "cd /home/testuser/.dotfiles && "
                "python3 bootstrap.py -v "
                "--git-name 'Testy McTestFace' "
                "--git-email 'testy@test.com' "
                "--weather-location 'Seattle' "
                "< /dev/null"
            ),
        ]
        if not run_exec(
            runtime,
            container_name,
            bootstrap_cmd,
            timeout=BOOTSTRAP_TIMEOUT_SECS,
            label="bootstrap.py",
        ):
            return False

        # The checkout is read-only. Appending like a third-party installer
        # must succeed locally and survive the next bootstrap.
        if not run_exec(
            runtime,
            container_name,
            ["sh", "-ec", "for file in ~/.bashrc ~/.zshrc; do "
             "test ! -L \"$file\" && test -f \"$file\" || exit 1; "
             "echo '# local installer edit' >> \"$file\"; done"],
            timeout=10,
            label="append local shell settings",
        ):
            return False

        # Idempotency: re-running bootstrap on an already-bootstrapped tree
        # must complete cleanly. Catches the family of "symlink already
        # exists, can't create", "download tries to overwrite valid state",
        # and "interactive prompt fires on re-run" bugs. CLI args still apply
        # on the second run, so configure_vcs_author won't re-prompt.
        # Per AGENTS.md "Migration / backwards-compat policy".
        if not run_exec(
            runtime,
            container_name,
            bootstrap_cmd,
            timeout=BOOTSTRAP_TIMEOUT_SECS,
            label="bootstrap.py (re-run, idempotency)",
        ):
            return False

        return run_integration_checks(runtime, container_name)
    finally:
        remove_container(runtime, container_name)


def _make_timeout_exec_fn(base_cmd: list[str]) -> ExecFn:
    """Build an exec_fn that prefixes commands with `base_cmd` and handles timeouts."""

    def exec_fn(cmd: list[str]) -> subprocess.CompletedProcess:
        full_cmd = [*base_cmd, *cmd]
        try:
            return subprocess.run(
                full_cmd, capture_output=True, text=True, check=False,
                timeout=CHECK_TIMEOUT_SECS,
            )
        except subprocess.TimeoutExpired as e:
            # Synthesize rc=124 so the check sees a failure instead of hanging the suite.
            return subprocess.CompletedProcess(
                args=full_cmd,
                returncode=124,
                stdout=_as_text(e.stdout),
                stderr=_as_text(e.stderr) + f"\n<timed out after {CHECK_TIMEOUT_SECS}s>",
            )

    return exec_fn


def run_checks(checks: list[Check], exec_fn: ExecFn) -> bool:
    """Run a check suite, log each result, return overall pass."""
    all_passed = True
    for check in checks:
        result = check(exec_fn)
        if result.passed:
            logging.info(f"  ✓ {result.name}")
        else:
            logging.error(f"  ✗ {result.name}: {result.detail}")
            all_passed = False
    return all_passed


def run_integration_checks(runtime: str, container_name: str) -> bool:
    """Run the BOOTSTRAP_CHECKS suite inside `container_name`."""
    exec_fn = _make_timeout_exec_fn([runtime, "exec", container_name])
    return run_checks(BOOTSTRAP_CHECKS, exec_fn)


def run_native_test(repo_root: Path) -> bool:
    """Run native host smoke tests against the current machine's bootstrapped state."""
    home = str(Path.home())
    dotfiles = str(repo_root.resolve())
    platform = sys.platform
    checks = build_native_checks(home, dotfiles, platform=platform)
    logging.info(f"running {len(checks)} native checks (platform={platform})")
    exec_fn = _make_timeout_exec_fn([])
    return run_checks(checks, exec_fn)


def run_shell_syntax_tests() -> bool:
    repo_root = Path(__file__).parent
    all_passed = True

    def check_syntax(shell: str, filepath: Path) -> bool:
        result = subprocess.run(
            [shell, "-n", str(filepath)],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            logging.error(f"{shell} -n {filepath} failed:\n{result.stderr}")
            return False
        logging.debug(f"{shell} -n {filepath}: OK")
        return True

    # POSIX syntax check on shell_profile/*.sh
    shell_profile_dir = repo_root / "shell_profile"
    if shell_profile_dir.is_dir():
        for sh_file in sorted(shell_profile_dir.glob("*.sh")):
            if not check_syntax("sh", sh_file):
                all_passed = False

    # bash -n on .bash_profile and .bashrc
    for name in [".bash_profile", ".bashrc"]:
        filepath = repo_root / name
        if filepath.exists() and not check_syntax("bash", filepath):
            all_passed = False

    # zsh -n on .zshrc and .zshenv (skip if zsh not installed)
    if shutil.which("zsh"):
        for name in [".zshrc", ".zshenv"]:
            filepath = repo_root / name
            if filepath.exists() and not check_syntax("zsh", filepath):
                all_passed = False
    else:
        logging.info("zsh not found, skipping zsh syntax checks")

    # sh -n on bin/ scripts with #!/bin/sh shebang
    bin_dir = repo_root / "bin"
    if bin_dir.is_dir():
        for entry in sorted(bin_dir.iterdir()):
            if not entry.is_file():
                continue
            try:
                first_line = entry.read_text().split("\n", 1)[0].strip()
            except (UnicodeDecodeError, PermissionError):
                continue
            if first_line == "#!/bin/sh" and not check_syntax("sh", entry):
                all_passed = False

    return all_passed


def run_pydotlib_tests(verbose: bool = False) -> bool:
    loader = unittest.TestLoader()
    repo_root = Path(__file__).parent
    suite = loader.discover(
        start_dir=str(repo_root / "_pydotlib" / "tests"),
        pattern="test_*.py",
        top_level_dir=str(repo_root),
    )

    print()
    print("=" * 70)
    print("Running tests")
    print("=" * 70)
    print()

    # Detach our log handler so that INFO/ERROR records from code under
    # test don't bypass unittest's stdout/stderr capture. assertLogs adds its
    # own handler so tests that exercise log assertions still work.
    root_logger = logging.getLogger()
    saved_handlers = root_logger.handlers[:]
    if not verbose:
        root_logger.handlers = []

    try:
        runner = unittest.TextTestRunner(
            verbosity=2 if verbose else 1, buffer=not verbose
        )
        result = runner.run(suite)
    finally:
        root_logger.handlers = saved_handlers

    print()
    print("=" * 70)
    print("Test Summary")
    print("=" * 70)
    print(f"Tests run: {result.testsRun}")
    print(f"Successes: {result.testsRun - len(result.failures) - len(result.errors)}")
    print(f"Failures: {len(result.failures)}")
    print(f"Errors: {len(result.errors)}")
    print(f"Skipped: {len(result.skipped)}")
    print("=" * 70)

    return result.wasSuccessful()


def discover_bin_test_scripts(repo_root: Path) -> list[Path]:
    """Return bin/ Python scripts that expose a `--run-tests` self-test hook.

    Discovered by content, not a hardcoded list: a testable script has a python
    shebang (`#!...python...`) and its source contains both the `--run-tests`
    marker and a `unittest.main` call — the shape of the self-test hook
    documented in AGENTS.md. Requiring `unittest.main` (not just the bare flag)
    avoids matching a script that merely mentions `--run-tests` in a comment or
    argparse help string, which would then be run for real and fail.
    """
    scripts: list[Path] = []
    bin_dir = repo_root / "bin"
    if not bin_dir.is_dir():
        return scripts
    for entry in sorted(bin_dir.iterdir()):
        if not entry.is_file():
            continue
        try:
            text = entry.read_text()
        except (UnicodeDecodeError, PermissionError):
            continue
        first_line = text.split("\n", 1)[0]
        has_python_shebang = first_line.startswith("#!") and "python" in first_line
        if has_python_shebang and "--run-tests" in text and "unittest.main" in text:
            scripts.append(entry)
    return scripts


def run_bin_script_tests(repo_root: Path, verbose: bool = False) -> bool:
    """Run each testable bin/ script's `--run-tests` suite in a subprocess.

    Subprocess isolation keeps a script's import-time side effects (e.g.
    logging.basicConfig) and any import failure from polluting or crashing
    this runner.
    """
    scripts = discover_bin_test_scripts(repo_root)
    if not scripts:
        logging.info("no bin/ scripts expose --run-tests; skipping")
        return True

    logging.info(f"running self-tests for {len(scripts)} bin/ script(s)")
    all_passed = True
    for script in scripts:
        cmd = [sys.executable, str(script), "--run-tests"]
        if verbose:
            cmd.append("-v")
        # In verbose mode stream the script's own unittest output; otherwise
        # capture it and surface only on failure (matches the container path).
        # stdin is closed so a stray interactive read fails fast, and a timeout
        # stops one hung suite from wedging the whole runner.
        try:
            result = subprocess.run(
                cmd,
                capture_output=not verbose,
                text=True,
                check=False,
                stdin=subprocess.DEVNULL,
                timeout=BIN_TEST_TIMEOUT_SECS,
            )
        except subprocess.TimeoutExpired as e:
            _log_subprocess_failure(
                f"  ✗ {script.name} self-tests timed out after {BIN_TEST_TIMEOUT_SECS}s",
                e.stdout,
                e.stderr,
            )
            all_passed = False
            continue

        if result.returncode == 0:
            # unittest writes its "Ran N tests" summary to stderr.
            match = re.search(r"Ran (\d+) test", result.stderr or "")
            count = ""
            if match:
                n = match.group(1)
                count = f" ({n} test{'' if n == '1' else 's'})"
            logging.info(f"  ✓ {script.name}{count}")
        elif result.returncode == 5:
            # unittest exit 5 = "NO TESTS RAN": the hook is wired but collected
            # no tests (e.g. mid-TDD). Surface it, but don't fail the suite.
            logging.warning(
                f"  ⚠ {script.name}: --run-tests hook ran but collected no tests"
            )
        else:
            _log_subprocess_failure(
                f"  ✗ {script.name} self-tests failed (exit {result.returncode})",
                result.stdout,
                result.stderr,
            )
            all_passed = False
    return all_passed


def main() -> int:
    args_parser = argparse.ArgumentParser()
    args_parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable verbose output (DEBUG level logging)",
    )
    args_parser.add_argument(
        "--runtime",
        choices=RUNTIME_CHOICES,
        default=RUNTIME_AUTO,
        help="Container runtime for integration tests (default: auto-detect, podman preferred)",
    )
    args_parser.add_argument(
        "--no-docker",
        action="store_true",
        help="Skip container integration tests",
    )
    only = args_parser.add_mutually_exclusive_group()
    only.add_argument(
        "--docker-only",
        action="store_true",
        help="Run only container integration tests",
    )
    only.add_argument(
        "--native-only",
        action="store_true",
        help="Run only native host smoke tests",
    )
    args_parser.add_argument(
        "--native",
        action="store_true",
        help="Include native host smoke tests (for macOS development)",
    )

    args = args_parser.parse_args()

    log_handler = logging.StreamHandler(sys.stdout)
    log_handler.setFormatter(ColoredLogFormatter())

    logging.getLogger().addHandler(log_handler)
    logging.getLogger().setLevel(logging.DEBUG if args.verbose else logging.INFO)

    run_syntax_and_unit = not args.docker_only and not args.native_only
    run_docker = not args.no_docker and not args.native_only
    run_native = args.native or args.native_only

    if not run_syntax_and_unit and not run_docker and not run_native:
        args_parser.error("flag combination results in no tests being selected")

    repo_root = Path(__file__).parent

    if run_syntax_and_unit:
        if not run_shell_syntax_tests():
            logging.critical("shell syntax tests failed - aborting")
            return 1

        if not run_pydotlib_tests(verbose=args.verbose):
            logging.critical("pydotlib unit tests failed - aborting")
            return 1

        if not run_bin_script_tests(repo_root, verbose=args.verbose):
            logging.critical("bin/ script self-tests failed - aborting")
            return 1

    if run_docker:
        runtime = detect_runtime(args.runtime)
        logging.info(f"using container runtime: {runtime}")
        if not check_runtime(runtime):
            return 1

        flavors = discover_flavors(repo_root)
        if not flavors:
            logging.warning(f"no Dockerfiles found under {repo_root / 'tests' / 'docker'}")

        all_passed = True
        for flavor in flavors:
            if not run_container_test(runtime, repo_root, flavor):
                all_passed = False
        if not all_passed:
            return 1

    if run_native:
        if not run_native_test(repo_root):
            logging.critical("native host tests failed")
            return 1

    logging.info("All tests passed!")

    return 0


if __name__ == "__main__":
    sys.exit(main())
