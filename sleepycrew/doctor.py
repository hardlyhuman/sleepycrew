"""Local provider and project checks for the doctor command."""

import json
import os
import re
import shutil
from pathlib import Path

from .antigravity import account_provider_only, agy_path, build_agy_command
from .core import build_command, workflow_stages
from .gemini_setup import auth_method
from .process import ProcessFailure, run_probe

PROBE_TIMEOUT = 5
VERSION = re.compile(
    r"^[ \t]*(?:(?:codex(?:-cli)?|claude(?: code)?|gemini(?: cli)?|agy|antigravity(?: cli)?)"
    r"(?: version)?[ \t]+|version[: \t]+)?v?"
    r"([0-9]{1,5}(?:\.[0-9]{1,5}){2,3}(?:-(?:alpha|beta|rc|preview|dev|nightly)(?:[.-]?[0-9]{1,8})?)?)"
    r"(?:[.+-][a-z0-9.+-]+)?(?: \(Claude Code\))?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
OPTION_LINE = re.compile(r"^[ \t]*(-[\w-]+(?:,[ \t]*-[\w-]+)*)(?=[ \t=,]|$)", re.MULTILINE)


def probe_environment():
    # Keep install and local config locations, but leave credential variables out.
    env = {
        name: os.environ[name]
        for name in (
            "HOME",
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
            "XDG_CACHE_HOME",
            "XDG_STATE_HOME",
            "XDG_RUNTIME_DIR",
            "CODEX_HOME",
            "CLAUDE_CONFIG_DIR",
            "GEMINI_CLI_HOME",
        )
        if name in os.environ
    }
    path = os.environ.get("PATH", os.defpath).split(os.pathsep)
    env.update(
        PATH=os.pathsep.join(entry for entry in path if os.path.isabs(entry)),
        LC_ALL="C",
        NO_COLOR="1",
        PAGER="cat",
        CI="1",
        NO_UPDATE_NOTIFIER="1",
        DISABLE_AUTOUPDATER="1",
    )
    return env


def options(help_text):
    return {flag for line in OPTION_LINE.findall(help_text) for flag in re.split(r"[ ,]+", line)}


def lists_command(help_text, command):
    section = re.search(
        r"^(?:Available )?Commands:[ \t]*\n((?:[ \t]+[^\n]*\n|\n)*)",
        help_text + "\n",
        re.MULTILINE | re.IGNORECASE,
    )
    return bool(
        section and re.search(rf"^[ \t]+{re.escape(command)}(?=[ \t|\[]|$)", section[1], re.MULTILINE)
    )


def required_options(cfg, name):
    """Use the live command builders so the report tracks the flags we pass."""
    if name == "agy":
        argv = build_agy_command(name)
        return {(): {arg for arg in argv if arg.startswith("--")}}

    required = {(): set()}
    models = cfg.get("models", {})
    for stage in workflow_stages(cfg["planning_provider"], cfg["review_provider"]):
        if stage.agent != name:
            continue
        # A placeholder keeps arbitrary config values out of the option list.
        model = "doctor-model" if models.get(f"{name}_{stage.name}", models.get(name)) else None
        argv = build_command(stage, Path("policy.toml"), model)[1:]
        if name == "codex":
            index = argv.index("exec")
            required[()] |= {arg for arg in argv[:index] if arg.startswith("-")}
            required.setdefault(("exec",), set()).update(
                arg for arg in argv[index + 1 :] if len(arg) > 1 and arg.startswith("-")
            )
        else:
            required[()] |= {arg for arg in argv if arg.startswith("--")}
    if name == "codex" and cfg["strict_weekly_quota"]:
        required[("app-server",)] = {"--listen"}
    return required


def check_flags(name, required, root_help, probe):
    if not options(root_help):
        print("  Flags unknown. Check that this CLI can display its help.")
        return False
    ok = True
    for scope, flags in required.items():
        label = " ".join((name, *scope))
        if scope and not lists_command(root_help, scope[0]):
            print(f"  {label} is missing from help. Install a compatible {name} release.")
            ok = False
            continue
        try:
            help_text = probe(*scope, "--help") if scope else root_help
        except ProcessFailure as exc:
            print(f"  Flags unknown for {label}. Help {exc}. Check the installation.")
            ok = False
            continue
        advertised = options(help_text)
        if not advertised:
            print(f"  Flags unknown for {label}. Check that its help lists options.")
            ok = False
            continue
        for status, group in (("advertised", flags & advertised), ("missing", flags - advertised)):
            if group:
                print(f"  {label} flags {status} · {', '.join(sorted(group))}")
        if flags - advertised:
            print(f"  Install a {name} release that advertises the missing flags.")
            ok = False
    return ok


def cli_auth(name, root_help, probe):
    command = "auth" if name == "claude" else "login"
    if not lists_command(root_help, command):
        return None
    command_help = probe(command, "--help")
    if name == "agy":
        if "--status" not in options(command_help):
            return None
        result, output = probe(command, "--status", accept_failure=True)
    else:
        if not lists_command(command_help, "status"):
            return None
        result, output = probe(command, "status", accept_failure=True)
    if name == "claude":
        try:
            status = json.loads(output)
        except ValueError:
            return None
        if isinstance(status, dict) and status.get("loggedIn") is False:
            return False
        return True if result == 0 and isinstance(status, dict) and status.get("loggedIn") is True else None

    # The Codex status command includes the sign-in method and can include a key.
    # Consume the status marker only. Antigravity's adapter uses the exit status.
    if re.search(r"(?im)^[ \t]*(?:you are )?not (?:logged in|signed in|authenticated)\b", output):
        return False
    if result == 0 and (name == "agy" or re.search(r"(?im)^[ \t]*logged in (?:using|with)\b", output)):
        return True
    return None


def check_auth(name, root_help, probe):
    if name == "gemini":
        if auth_method():
            print("  Auth configured locally. Credential validity is unverified.")
            return True
        print("  Auth method undetected. Check Gemini settings or run ./crew login-gemini.")
        return False
    if name == "agy":
        try:
            account_provider_only()
        except ValueError:
            print(
                "  Auth blocked. Check Antigravity settings and select account login before running agy login."
            )
            return False

    env_keys = {
        "claude": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"),
        "codex": ("CODEX_API_KEY",),
        "agy": (),
    }[name]
    if any(os.environ.get(key) for key in env_keys):
        print("  Auth configured in the environment. Credential validity is unverified.")
        return True

    login = {"claude": "claude auth login", "codex": "codex login", "agy": "agy login"}[name]
    try:
        signed_in = cli_auth(name, root_help, probe)
    except ProcessFailure as exc:
        print(f"  Auth unknown. The status check {exc}. Check sign-in with {login}.")
        return False
    if signed_in is True:
        print("  Auth signed in according to the CLI.")
        return True
    if signed_in is False:
        print(f"  Auth signed out. Run {login}.")
    else:
        print(
            f"  Auth unknown. Check sign-in with {login} and verify that the CLI provides a status command."
        )
    return False


def check_provider(cfg, name, cwd, env):
    try:
        binary = agy_path(env["PATH"]) if name == "agy" else shutil.which(name, path=env["PATH"])
    except ValueError:
        binary = None
    if not binary:
        location = (
            "an absolute PATH directory or ~/.local/bin" if name == "agy" else "an absolute PATH directory"
        )
        print(f"{name} · missing. Install {name} in {location}.")
        print("  Version, flags, and auth unavailable.")
        return False

    def probe(*args, accept_failure=False):
        result, output = run_probe([binary, *args], cwd, PROBE_TIMEOUT, env)
        if accept_failure:
            return result, output
        if result != 0:
            raise ProcessFailure("exited unsuccessfully")
        return output

    try:
        versions = set(VERSION.findall(probe("--version")))
    except ProcessFailure as exc:
        print(f"{name} · found, version unavailable. The version check {exc}. Check the installation.")
        version_ok = False
    else:
        version_ok = len(versions) == 1
        summary = (
            f"version {next(iter(versions))}"
            if version_ok
            else "version unknown. Check the installed release."
        )
        print(f"{name} · found, {summary}")

    try:
        root_help = probe("--help")
    except ProcessFailure as exc:
        print(f"  Flags unknown. Help {exc}. Check the installation.")
        root_help = ""
        flags_ok = False
    else:
        flags_ok = check_flags(name, required_options(cfg, name), root_help, probe)
    auth_ok = check_auth(name, root_help, probe)
    return version_ok and flags_ok and auth_ok


def show_doctor(cfg, cwd):
    env = probe_environment()
    print(f"Provider health · research via {cfg['research_provider']}")
    names = ["codex", cfg["research_provider"]]
    if "claude" in (cfg["planning_provider"], cfg["review_provider"]):
        names.insert(0, "claude")
    providers = [check_provider(cfg, name, cwd, env) for name in names]
    if cfg["review_provider"] == "freellmapi":
        from .freellmapi_review import gateway_key

        try:
            gateway_key()
        except ProcessFailure:
            print("FreeLLMAPI · local credential unavailable. Configure the local gateway.")
            providers.append(False)
        else:
            print("FreeLLMAPI · local credential configured. Endpoint and model availability unverified.")
    source = str(cfg["miner"]) if "miner" in cfg else cfg["sleepytoken"].executable
    dependencies = [
        ("Git", shutil.which("git", path=env["PATH"]), "Install Git in an absolute PATH directory."),
        (
            "Sleepytoken launcher",
            shutil.which(source, path=env["PATH"]),
            "Set miner to an executable Sleepytoken launcher.",
        ),
        ("Gemini policy", cfg["policy"].is_file(), "Set policy to an existing Gemini policy file."),
    ]
    for key, path in cfg["projects"].items():
        dependencies.append(
            (
                f"Project {key}",
                path is None or (path / ".git").exists(),
                "Set the project root to a Git checkout or use null for a standalone project.",
            )
        )
    for label, found, action in dependencies:
        print(f"{label} · OK" if found else f"{label} · missing. {action}")
    print(
        "Help shows advertised flags. Model access and runtime permissions remain unverified. No inference was started."
    )
    return 0 if all(providers) and all(found for _, found, _ in dependencies) else 1
