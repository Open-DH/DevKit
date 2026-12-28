# SPDX-License-Identifier: Apache-2.0
"""External projects for the emulator-only CLI. Leave app new unchanged."""
import configparser
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

from . import sdk
from .errors import DevkitError, EXIT_CONFIG
from .output import emit_json
from .paths import KIT

STARTER = Path(__file__).with_name("starter")
PROFILE = "usa-sop-10.031"


def add_commands(sub, common):
    for name, help_text in (
        ("create", "create an external project in ./ID"),
        ("doctor", "check project, SDK, packaging and emulator readiness"),
        ("build", "compile the project and check its target ABI"),
        ("run", "build and run on the running emulator"),
        ("test", "run the project's UI suite and lifecycle conformance"),
        ("package", "build and verify a development-only gdh bundle"),
    ):
        p = sub.add_parser(name, parents=[common], help=help_text)
        p.set_defaults(run=command)
        if name == "create":
            p.add_argument("app_id", metavar="ID")
            p.add_argument("--name")
            p.add_argument("--dir")
        else:
            p.add_argument("--sdk", help="directory containing sdk.json")
            p.add_argument("--asset-root")
            p.add_argument("--state-dir")
        if name == "run":
            p.add_argument("--screenshot", metavar="PNG")
        if name == "test":
            p.add_argument("--results", metavar="DIR")


def fail(message, hint=None):
    raise DevkitError("app_project", message, hint=hint, exit_code=EXIT_CONFIG)


def create(args):
    sys.path.insert(0, str(Path(KIT) / "tools"))
    import new_app
    ident = args.app_id
    title = args.name or ident.replace("-", " ").title()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}", ident):
        fail("Use a lowercase app ID of 1-31 letters, digits or hyphens, starting with a letter or digit.")
    if not re.fullmatch(r"[A-Za-z0-9][ A-Za-z0-9.-]{0,30}", title):
        fail("Use a short ASCII title with letters, digits, spaces, dots or hyphens.")
    short = title.removeprefix("OpenDH ").strip()
    if not short or title != title.strip() or len(short) > 24:
        fail("Choose a title up to 24 characters excluding the OpenDH prefix and no surrounding spaces.")
    try:
        dest = new_app.generate(ident, short, args.dir or ident)
    except SystemExit as exc:
        fail(str(exc))
    for src, target in (("main.c", "src/main.c"), ("README.md", "README.md"),
                        ("ignore", ".gitignore"), ("local.ini.example", "local.ini.example"),
                        ("ui.py", "tests/ui.py")):
        text = (STARTER / src).read_text().replace("@ID@", ident).replace("@NAME@", short)
        path = dest / target
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
    manifest = dest / "app.manifest"
    manifest.write_text(manifest.read_text().replace("name=" + short, "name=" + title))
    (dest / "project.ini").write_text("[project]\nversion = 0.1.0\nsdk = " + sdk.lock()["id"] + "\n")
    make = dest / "Makefile"
    recipe = re.sub(r"^KIT +\?=.*$", "KIT ?= $(DEVKIT)/opendh_kit/hu", make.read_text(), flags=re.M)
    recipe = recipe.replace(" $(KIT)/odh_gl.c", "").replace(" -lEGL -lGLESv2", "")
    make.write_text(recipe.replace("$(OPENDH_CC) $(CFLAGS)", '"$(OPENDH_CC)" $(CFLAGS)'))
    ini = dest / "conformance.ini"
    ini.write_text(ini.read_text().split("# genesisctl emulator run/test")[0].rstrip() +
                   "\n\n[qemu]\nknob = direction\nregion = 44 195 1192 85\n"
                   "touch = screen\ntap = 1030 230\npush = leaves\n")
    return {"app": ident, "dir": str(dest), "next": "cd %s && genesisctl app doctor" % shlex.quote(str(dest))}


def metadata():
    conf = configparser.ConfigParser(interpolation=None)
    conf.read_string("[card]\n" + Path("app.manifest").read_text())
    for path in ("project.ini", "conformance.ini"):
        if Path(path).is_file():
            conf.read_string(Path(path).read_text(), source=path)
    if Path("local.ini").exists():
        local = configparser.ConfigParser(interpolation=None)
        local.read_string(Path("local.ini").read_text())
        if local.sections() != ["paths"] or set(local["paths"]) - {"assets", "state", "sdk"}:
            fail("local.ini accepts only [paths] with sdk, assets and state.")
        conf["paths"] = dict(local["paths"])
    card, app = conf["card"], conf["app"]
    ident = card["id"]
    version = conf.get("project", "version", fallback="0.1.0")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}", ident) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        fail("Invalid app id or version. Use lowercase ids and a three-part numeric version.")
    exe = "/home/meego/opendh/apps/%s/%s" % (ident, ident)
    if (card["manifest"] != "2" or card["kit"] != "0.2" or card["home"] != "0"
            or card["exec"] != exe or app["argv"] != exe or app["id"] != ident
            or app["stage"] != "${DIR}/out/%s -> %s" % (ident, exe)):
        fail("Expected a single executable, App Kit 0.2, Home off and matching v2 manifest and conformance paths.")
    return conf, ident, version


def configure(args, config):
    def resolve(option, env, key):
        value = option or os.getenv(env) or config.get("paths", key, fallback=None)
        return str(Path(value).expanduser().resolve()) if value else None
    path = resolve(args.sdk, "OPENDH_SDK", "sdk")
    if not path and os.getenv("OPENDH_CC"):
        wrapper = Path(os.environ["OPENDH_CC"]).resolve()
        if wrapper.name != "opendh-cc" or wrapper.parent.name != "bin":
            fail("OPENDH_CC must point to the SDK bin/opendh-cc wrapper.",
                 "Unset OPENDH_CC or supply --sdk DIR. Host compilers target the wrong ABI.")
        path = str(wrapper.parent.parent)
    if path:
        os.environ["OPENDH_SDK"] = path
    return (resolve(args.asset_root, "OPENDH_QEMU_ASSETS", "assets"),
            resolve(args.state_dir, "OPENDH_APP_STATE", "state"))


def diagnose(config, assets, state):
    from .standalone import checks
    stamp_path = Path(sdk.paths()["stamp"])
    if stamp_path.exists() and not isinstance(json.loads(stamp_path.read_text()), dict):
        fail("Malformed sdk.json. Reinstall the pinned SDK in a fresh directory.")
    rows = checks(PROFILE, assets, state)
    paths = sdk.paths()
    row = next(r for r in rows if r["name"] == "compiler")
    row.update(detail=paths["dir"], fix="Set --sdk DIR or run genesisctl sdk setup at the intended SDK path.")
    expected = sdk.lock()["id"]
    if config.get("project", "sdk", fallback=expected) != expected:
        row.update(state="missing", fix="Project SDK pin differs. Use a DevKit with the pinned SDK or review the pin.")
    elif Path(paths["stamp"]).is_file():
        stamp = json.loads(Path(paths["stamp"]).read_text())
        if stamp.get("id") != expected or not sdk.installed():
            row.update(state="missing", fix="SDK version, lock or wrapper mismatch. Install %s in a fresh directory." % expected)
        elif not Path(paths["sysroot"]).is_dir():
            row.update(state="missing", fix="Incomplete sysroot. Reinstall the pinned SDK.")
        else:
            try:
                sdk.probe(paths["cc"])
            except (OSError, DevkitError) as exc:
                row.update(state="missing", detail=str(exc), fix="Use the pinned SDK on x86-64 Linux. Check wrapper permissions and target ELF32 i386.")
    try:
        from cryptography.hazmat.primitives.asymmetric import ed25519  # noqa: F401
        crypto = True
    except ImportError:
        crypto = False
    rows.append({"name": "development signing", "state": "ok" if crypto else "missing",
                 "detail": "Python cryptography", "fix": "Install python3-cryptography", "for": "package"})
    rows.append({"name": "App Kit", "state": "ok" if (Path(KIT)/"hu/odh_app.h").is_file() else "missing",
                 "detail": KIT, "fix": "Restore the full standalone DevKit checkout.", "for": "sdk"})
    for name in ("Makefile", "src/main.c"):
        if not Path(name).is_file():
            rows.append(dict(name=name, state="missing", detail="missing project input",
                             fix="Restore " + name, **{"for": "sdk"}))
    return rows


def execute(args):
    from . import standalone
    action = args.app_command
    if action == "create":
        return create(args)
    if not Path("app.manifest").exists():
        fail("No app.manifest here.", "cd into an external project or use genesisctl app create ID")
    config, ident, version = metadata()
    assets, state = configure(args, config)
    rows = diagnose(config, assets, state)
    missing = [r for r in rows if r["state"] == "missing"]
    if action == "doctor":
        return {"app": ident, "checks": rows, "ok": not missing}
    groups = {"host", "sdk"}
    if action == "package":
        groups.add("package")
    if action in ("run", "test"):
        groups.add("emulator")
    for row in missing:
        if row["for"] in groups:
            fail(row["name"] + ": " + row["detail"], row["fix"])
    env = dict(os.environ, DEVKIT=str(Path(KIT).parent), **sdk.build_env())
    # Use the same Make contract as emulator run, but force a rebuild across SDK changes.
    proc = subprocess.run(["make", "-B", "KIT=" + str(Path(KIT)/"hu")], env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if proc.returncode:
        fail(proc.stdout[-3000:], "Check Makefile, project dependencies and the selected compiler.")
    abi = sdk.abi("out/" + ident)
    if abi["problems"]:
        fail("; ".join(abi["problems"]), "Build with the pinned SDK for i386 and glibc <= 2.15.")
    if action == "package":
        from .devbundle import package
        return package(ident, version, abi, assets, PROFILE)
    if action == "build":
        return abi
    argv = ["emulator", "--profile", PROFILE, "--asset-root", assets]
    if state:
        argv.extend(["--state-dir", state])
    argv.extend([action, "--build", str(Path("out").resolve())])
    ini = str(Path("conformance.ini").resolve())
    if action == "test":
        argv.extend(["--suite", "conformance", "--app", ini])
        if Path("tests/ui.py").is_file():
            argv.extend(["--suite-file", "tests/ui.py"])
        if args.results:
            argv.extend(["--results", args.results])
    else:
        argv.append(ini)
        if args.screenshot:
            argv.extend(["--screenshot", args.screenshot])
    if getattr(args, "json", False):
        argv.append("--json")
    try:
        return standalone.main(argv)
    except Exception as exc:
        # The emulator loads its guest shell module dynamically.
        if type(exc).__name__ != "GuestShellError":
            raise
        fail(str(exc), "Let other guest commands finish, then retry. Use a separate --state-dir for concurrent work.")


def command(args):
    try:
        result = execute(args)
    except (OSError, ValueError, OverflowError, KeyError, configparser.Error) as exc:
        fail(str(exc), "Check project files, local.ini and the SDK directory.")
    if isinstance(result, int):
        return result
    result.setdefault("ok", True)
    if getattr(args, "json", False):
        emit_json(result)
    elif "checks" in result:
        for r in result["checks"]:
            print("%-8s %-20s %s" % (r["state"], r["name"], r["detail"]))
            if r["state"] != "ok":
                print("  fix: " + r["fix"])
    else:
        print(result.get("next") or json.dumps(result, indent=2))
    return 0 if result["ok"] else EXIT_CONFIG
