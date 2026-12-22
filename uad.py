#!/usr/bin/env python3
"""Move the UAD-2 plugins you don't use out of your plugin folders, and back again.

Run it without a command for guided menus.

Your choices live in a text file: one "keep", "move" or "new" per plugin.
Only plugins marked "move" are ever moved; "new" ones wait for you to decide.
A backup mirrors the original paths, so restoring is just moving files back.
"""
import argparse, curses, errno, fnmatch, getpass, json, os, platform, pwd, re, shlex, subprocess, sys, tempfile
from collections import defaultdict, namedtuple
from datetime import datetime
from pathlib import Path

ROOT = Path("/")
CHOICES = Path.home() / ".config/uad-tidy/plugins.txt"
BACKUPS = Path.home() / "UAD_Backup"
MANIFESTS = "Library/Application Support/Universal Audio/Manifest"
FORMATS = (  # kind, folder (searched recursively), file name ending
    ("AU", "Library/Audio/Plug-Ins/Components", ".component"),
    ("VST", "Library/Audio/Plug-Ins/VST", ".vst"),
    ("VST3", "Library/Audio/Plug-Ins/VST3", ".vst3"),
    ("AAX", "Library/Application Support/Avid/Audio/Plug-Ins", ".aaxplugin"),
    ("DPM", "Library/Application Support/Digidesign/Plug-Ins", ".dpm"),
    ("PDF", "Applications/Universal Audio/Documentation", ".pdf"),
)
UA = "Universal Audio"
HELP = "https://help.uaudio.com/hc/en-us/articles/"
ARCHIVES = HELP + "215267203-UAD-Software-Archives"
VERBS = ("keep", "move", "new")

Item = namedtuple("Item", "kind name mono path")  # path is relative to the scanned root


# ---- finding things ----

def scan(root):
    """Every UAD-2 plugin and manual under root: the live system or a backup."""
    items = []
    for kind, folder, ending in FORMATS:
        for parent, dirs, files in os.walk(root / folder):
            for entry in sorted(dirs + files):
                if not entry.endswith(ending):
                    continue
                name = entry[: -len(ending)]
                mono = name.endswith("(m)")
                name = name[:-3] if mono else name
                if kind == "PDF":
                    name = "UAD " + re.sub(r" Manual$", "", name)
                # UADx native plugins are called uaudio_*, so they never match.
                if name.startswith("UAD ") or name == "Console Recall":
                    items.append(Item(kind, name, mono, (Path(parent) / entry).relative_to(root)))
            dirs[:] = [d for d in dirs if not d.endswith(ending)]  # don't look inside bundles
    return items


def categories(root):
    found = {}
    for path in (root / MANIFESTS).glob("*/manifest.json"):
        try:
            found[path.parent.name] = json.loads(path.read_text("utf-8")).get("primary_category")
        except (OSError, ValueError, AttributeError):
            pass  # only used for grouping and for picking between duplicates
    return found


def words(name):
    return " " + " ".join(re.findall("[a-z0-9]+", re.sub("^UAD ", "", name).lower())) + " "


def owners(item, names):
    """The plugins an item belongs to. Only a manual can have several, or none."""
    if item.kind != "PDF" or item.name in names:
        return {item.name}
    title = words(item.name)
    inside = [n for n in names if words(n) in title]
    if inside:  # the longest name wins: "Pultec Pro Legacy" is not the manual of "Pultec"
        longest = max(len(words(n)) for n in inside)
        return {n for n in inside if len(words(n)) == longest}
    return {n for n in names if title in words(n)}  # one manual for MDWEQ5-3B and MDWEQ5-5B


def to_move(items, choices, names):
    """What the choices say to move. A shared manual only goes when all its plugins go."""
    chosen = []
    for item in items:
        belongs = owners(item, names)
        if belongs and all(choices.get(n) == "move" for n in belongs):
            chosen.append(item)
    return chosen


def home_folder(item, category):
    """The folder UA installs this item in, relative to the root."""
    base = Path(next(folder for kind, folder, _ in FORMATS if kind == item.kind))
    if item.kind in ("AU", "PDF"):
        return base
    if item.kind in ("AAX", "DPM"):
        return base / UA
    if item.mono:
        return base / UA / "UAD Mono"
    if item.name == "Console Recall":
        return base / UA / "UAD Console"
    return base / UA / (category.get(item.name) or "")


def find_duplicates(items, category):
    """[(copies, extras)]. Copies that aren't in extras stay; more than one when it's unclear."""
    groups = defaultdict(list)
    for item in items:
        if item.kind != "PDF":
            groups[item.kind, item.name, item.mono].append(item)

    def rank(item):
        folder = item.path.parent
        home = home_folder(item, category)
        unknown = item.kind in ("VST", "VST3") and home.name == UA  # UA doesn't say which category
        if folder == home and not unknown:
            return 0
        if item.kind in ("VST", "VST3") and folder.parent.name == UA:
            return 1  # in some other category
        return 2 if folder.name == UA and item.kind != "AU" else 3

    result = []
    for copies in groups.values():
        if len(copies) > 1:
            best = min(map(rank, copies))
            result.append((copies, [c for c in copies if rank(c) > best]))
    return result


# ---- your choices ----

def load_choices():
    choices = {}
    if not CHOICES.exists():
        return choices
    for number, line in enumerate(CHOICES.read_text("utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        verb, _, name = line.partition(" ")
        name = name.strip()
        if verb not in VERBS or not name:
            sys.exit(f"{CHOICES}:{number}: expected 'keep|move|new  PLUGIN NAME', got: {line}")
        if choices.get(name, verb) != verb:
            sys.exit(f"{CHOICES}:{number}: {name} is listed twice with different choices")
        choices[name] = verb
    return choices


def save_choices(choices, category):
    groups = defaultdict(list)
    for name in choices:
        groups[category.get(name) or "Other"].append(name)
    lines = ["# keep = leave installed, move = move to backup, new = undecided (left installed)"]
    for group in sorted(groups):
        lines += ["", f"# {group}"]
        lines += [f"{choices[n]:<5} {n}" for n in sorted(groups[group], key=str.lower)]
    CHOICES.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=CHOICES.parent)
    with os.fdopen(handle, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(temp, CHOICES)


def current_choices(items):
    """Saved choices, plus every installed plugin that isn't in there yet as "new"."""
    choices = load_choices()
    for item in items:
        if item.kind != "PDF":
            choices.setdefault(item.name, "new")
    return choices


def matching(names, patterns):
    """Names matching any pattern: case-insensitive, * and ? allowed, leading "UAD " optional."""
    found = set()
    for pattern in patterns:
        p = pattern.lower()
        hits = {n for n in names if fnmatch.fnmatchcase(n.lower(), p)
                or fnmatch.fnmatchcase(n.lower(), "uad " + p)}
        if not hits:
            sys.exit(f"No plugin matches '{pattern}' (try '*{pattern}*')")
        found |= hits
    return found


# ---- moving ----

def sudo(*command):
    # -v first: asks once, refreshes the timer, and stops everything if the password fails
    if subprocess.run(["sudo", "-v"]).returncode:
        sys.exit("No admin rights, stopped.")
    return subprocess.run(["sudo", *command]).returncode == 0


def move(src, dst):
    """Move without ever overwriting. Returns an error message, or None when it worked."""
    if os.path.lexists(dst):
        return "already exists at destination"
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
    except PermissionError:
        if not sudo("mkdir", "-p", str(dst.parent)):
            return "could not create destination folder"
    try:
        os.rename(src, dst)
        return None
    except OSError as e:
        if e.errno not in (errno.EACCES, errno.EPERM, errno.EXDEV):
            return e.strerror
    # Not ours, or on another disk: mv handles both.
    if sudo("mv", "-n", str(src), str(dst)) and os.path.lexists(dst) and not os.path.lexists(src):
        return None
    return "mv failed"


def copy(src, dst):
    """Copy without ever overwriting or leaving half a plugin behind. Returns an error or None."""
    if os.path.lexists(dst):
        return "already exists at destination"
    partial = dst.with_name(f".{dst.name}.uad-tidy-partial")
    parent = next(p for p in dst.parents if p.exists())
    if os.access(parent, os.W_OK) and os.access(src, os.R_OK):
        def run(*command):
            return subprocess.run(command).returncode == 0
    else:
        run = sudo
    try:
        if (run("mkdir", "-p", str(dst.parent)) and run("rm", "-rf", str(partial))
                and run("ditto", str(src), str(partial)) and run("mv", "-n", str(partial), str(dst))
                and os.path.lexists(dst)):
            return None
        return "copy failed"
    finally:
        if os.path.lexists(partial):
            run("rm", "-rf", str(partial))


def transfer(pairs, action=move):
    done, failed = [], 0
    for item, src, dst in pairs:
        error = action(src, dst)
        if error:
            failed += 1
            print(f"{paint('FAILED', 31)}  {src}: {error}", file=sys.stderr)
        else:
            done.append(item)
            print(f"{paint('done', 32)}    {label(item)}")
    print(f"\n{summary(done)} done, {failed} failed.")
    return 1 if failed else 0


def summary(items):
    counts = defaultdict(int)
    for item in items:
        counts[item.kind + (" mono" if item.mono else "")] += 1
    return f"{len(items)} item{'' if len(items) == 1 else 's'}" + (f" ({', '.join(f'{n} {k}' for k, n in counts.items())})" if items else "")


def paint(text, code):
    return f"\033[{code}m{text}\033[0m" if sys.stdout.isatty() and "NO_COLOR" not in os.environ else text


def label(item):
    return f"{item.kind:<5} {item.name}{' (mono)' if item.mono else ''}"


def confirm(question, args):
    if args.yes:
        return True
    try:
        return input(f"{question} [y/N] ").strip().lower() == "y"
    except EOFError:
        return False


# ---- commands ----

def uad_version():
    base = ROOT / "Library/Application Support" / UA
    for path, pattern in ((base / "UA.xml", r"<swVersionString>([\d.]+)<"),
                          (base / "UA Connect/receipts/apps/UAD2/receipt.json", r'"version": *"([\d.]+)"')):
        try:
            found = re.search(pattern, path.read_text("utf-8", errors="replace"))
        except OSError:
            continue
        if found:
            return found[1]
    return None


def cmd_scan(args):
    items = scan(ROOT)
    choices = current_choices(items)
    installed = {i.name for i in items if i.kind != "PDF"}
    print("UAD Software:", uad_version() or "version unknown")
    print("Installed:   ", summary(items))
    print("Choices:     ", ", ".join(f"{sum(choices[n] == v for n in installed)} {v}" for v in VERBS))
    print("Duplicates:  ", len(find_duplicates(items, categories(ROOT))))


def cmd_list(args):
    items = scan(ROOT)
    installed = {i.name for i in items}
    choices = current_choices(items)
    for verb, color in zip(VERBS, (32, 31, 33)):
        names = sorted((n for n in choices if choices[n] == verb), key=str.lower)
        print(paint(f"\n{verb} ({len(names)})", color))
        for name in names:
            print(f"  {name}{'' if name in installed else '  (not installed)'}")


def cmd_choose(args):
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("choose needs a terminal. Use keep, move or edit instead.")
    items = scan(ROOT)
    category = categories(ROOT)
    picker = Picker(current_choices(items), category, {i.name for i in items})
    if curses.wrapper(picker.run):
        save_choices(picker.choices, category)
        print("Saved:", ", ".join(f"{list(picker.choices.values()).count(v)} {v}" for v in VERBS))
    else:
        print("Nothing changed.")


def cmd_edit(args):
    save_choices(current_choices(scan(ROOT)), categories(ROOT))
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nano"
    subprocess.run([*shlex.split(editor), str(CHOICES)])
    load_choices()  # report typos now, not at apply time


def cmd_mark(args):
    choices = current_choices(scan(ROOT))
    for name in sorted(matching(choices, args.plugin)):
        choices[name] = args.command
        print(f"{args.command}  {name}")
    save_choices(choices, categories(ROOT))


def cmd_import(args):
    text = args.script.read_text("utf-8", errors="replace").replace("\r", "")
    block = re.search(r"^plugins=\(\s*\n(.*?)^\s*\)\s*$", text, re.M | re.S)
    if not block:
        sys.exit(f"No plugin list found in {args.script}")
    old = {name: "keep" if mark else "move"
           for mark, name in re.findall(r'^[ \t]*(#?)[ \t#]*"([^"\n]+)"', block[1], re.M)}
    for line in block[1].splitlines():
        if line.strip() and not re.match(r'\s*(#|"[^"]+")', line):
            print(f"Could not read this line, skipped: {line.strip()}")
    choices = {**current_choices(scan(ROOT)), **old}
    save_choices(choices, categories(ROOT))
    print(f"Imported {sum(v == 'keep' for v in old.values())} keep, {sum(v == 'move' for v in old.values())} move.")


def move_to_backup(chosen, args):
    if not chosen:
        print("Nothing to move.")
        return 0
    run = args.backup / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    print(f"\n{summary(chosen)} -> {run}")
    if args.dry_run:
        return 0
    if not confirm("Move them?", args):
        return 1
    status = transfer([(i, ROOT / i.path, run / i.path) for i in chosen])
    if not args.yes and run.exists():
        subprocess.run(["open", str(run)])
    return status


def cmd_apply(args):
    items = scan(ROOT)
    choices = current_choices(items)
    chosen = to_move(items, choices, set(choices) | set(categories(ROOT)))
    for item in chosen:
        print(f"{label(item):<55} {ROOT / item.path.parent}")
    undecided = sum(v == "new" for v in choices.values())
    if undecided:
        print(f"\n{undecided} plugins are still undecided and stay installed.")
    return move_to_backup(chosen, args)


def cmd_duplicates(args):
    found = find_duplicates(scan(ROOT), categories(ROOT))
    for copies, extras in found:
        print(f"\n{label(copies[0])}")
        unclear = len(copies) - len(extras) > 1
        for c in copies:
            print(f"  {'move  ' if c in extras else 'unsure' if unclear else 'keep  '} {ROOT / c.path}")
    if not found:
        print("No duplicates.")
        return 0
    if any(len(copies) - len(extras) > 1 for copies, extras in found):
        print("\nunsure = can't tell which copy UA installed, so these stay.")
    return move_to_backup([e for _, extras in found for e in extras], args)


def backups_in(base):
    """[(folder, items)], newest first. base holds all backups, or is one single backup."""
    single = any((base / folder).is_dir() for _, folder, _ in FORMATS)
    runs = [base] if single else sorted((d for d in base.glob("*") if d.is_dir()), reverse=True)
    return [(run, items) for run in runs for items in [scan(run)] if items]


def loose_items(source):
    """Plugins anywhere under source, whatever the layout, such as an old UAD_Backup folder."""
    paths = []
    endings = tuple(ending for kind, _, ending in FORMATS if kind != "PDF")
    if source.name.endswith(endings):
        paths.append(source)
    else:
        for parent, dirs, files in os.walk(source):
            manuals = [f for f in files if f.endswith(".pdf")] if "Documentation" in Path(parent).parts else []
            paths += [Path(parent) / e for e in dirs + files if e.endswith(endings)]
            paths += [Path(parent) / f for f in manuals]
            dirs[:] = [d for d in dirs if not d.endswith(endings)]
    # Copies the old tool put in "Duplicates" only count when there is no other
    for path in sorted(paths, key=lambda p: ("Duplicates" in p.parts, str(p))):
        kind, ending = next((k, e) for k, _, e in FORMATS if path.name.endswith(e))
        name = path.name[: -len(ending)]
        mono = name.endswith("(m)")
        name = name[:-3] if mono else name
        if kind == "PDF":
            name = "UAD " + re.sub(r" Manual$", "", name)
        if name.startswith("UAD ") or name == "Console Recall":
            yield Item(kind, name, mono, path)


def restore_sources(args):
    """[(item, from, to)] for everything that could be restored, best source first."""
    if not args.source:
        found = backups_in(args.backup)
        if not found:
            sys.exit(f"No backups in {args.backup}")
        # no names given: only undo the most recent move
        return [(i, run / i.path, ROOT / i.path)
                for run, items in (found if args.plugin else found[:1]) for i in items]
    if not args.source.exists():
        sys.exit(f"Not found: {args.source}")
    category = categories(ROOT)
    installed = {i[:3] for i in scan(ROOT)}
    result, skipped = [], 0
    for item in loose_items(args.source.absolute()):
        home = ROOT / home_folder(item, category)
        if item[:3] in installed:
            skipped += 1
        elif item.kind in ("DPM", "PDF") and not (home if item.kind == "PDF" else home.parent).is_dir():
            print(f"skip    {label(item)}: this Mac has no folder for it")
        else:
            result.append((item, item.path, home / item.path.name))
    if skipped:
        print(f"{skipped} already installed, left alone.")
    return result


def cmd_restore(args):
    sources = restore_sources(args)
    choices = load_choices()
    names = {i.name for i, _, _ in sources if i.kind != "PDF"}
    if args.plugin and sources:
        wanted = matching(names, args.plugin)
        known = names | set(choices) | set(categories(ROOT))
        sources = [s for s in sources if owners(s[0], known) & wanted]
    pairs, taken = [], set()
    for item, src, dst in sources:
        if dst in taken:
            continue  # the newest backup of a file wins
        taken.add(dst)
        if os.path.lexists(dst):
            print(f"skip    {label(item)}: already installed")
        else:
            pairs.append((item, src, dst))
            print(f"restore {label(item)}")
    if not pairs:
        print("Nothing to restore.")
        return 0
    print(f"\n{summary([p[0] for p in pairs])}{' (copied, your originals stay)' if args.source else ''}")
    if args.dry_run:
        return 0
    if not confirm("Restore them?", args):
        return 1
    status = transfer(pairs, copy if args.source else move)
    if args.plugin or args.source:  # asked for: don't move it away again next time
        choices.update({i.name: "keep" for i, _, dst in pairs if i.kind != "PDF" and os.path.lexists(dst)})
        save_choices(choices, categories(ROOT))
    return status


# ---- permissions ----

def permission_targets(items):
    """[(path, recursive)]: UA's own folders, plus only the UAD plugins in the shared AU folder."""
    targets = []
    for kind, folder, _ in FORMATS:
        if kind == "AU":
            targets.append((ROOT / folder, False))
            targets += [(ROOT / i.path, True) for i in items if i.kind == "AU"]
        else:
            targets.append((ROOT / folder if kind == "PDF" else ROOT / folder / UA, True))
    return [t for t in targets if t[0].is_dir()]


def acl_users(path):
    out = subprocess.run(["/bin/ls", "-led", str(path)], capture_output=True, text=True, errors="replace").stdout
    return sorted(set(re.findall(r"^\s*\d+: user:(\S+)", out, re.M)))


def owner_name(path):
    uid = path.stat().st_uid
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def cmd_permissions(args):
    items = scan(ROOT)
    targets = permission_targets(items)
    if args.action == "status":
        plugins = [p for p, _ in targets if p.name.endswith(".component")]
        for path, _ in targets:
            if path not in plugins:
                ok = os.access(path, os.W_OK)
                print(f"{paint('ok      ', 32) if ok else paint('no write', 31)} {path}")
                print(f"         owner: {', '.join([owner_name(path), *acl_users(path)])}")
        locked = [p for p in plugins if not os.access(p, os.W_OK)]
        if plugins:
            print(f"{paint('no write', 31) if locked else paint('ok      ', 32)} UAD plugins in the AU folder"
                  f" ({len(locked)} of {len(plugins)} not writable)")
        print("\nNo write access is fine: you're asked for your password when it's needed.")
        return 0
    user = args.user or getpass.getuser()
    try:
        pwd.getpwnam(user)
    except KeyError:
        sys.exit(f"No such user: {user}")
    print({"own": f"Make {user} the owner of", "share": f"Also give {user} write access to",
           "unshare": f"Remove {user}'s extra write access from"}[args.action], "these folders:")
    for path, recursive in targets:
        if not path.name.endswith(".component"):
            print(f"  {path}{'' if recursive else '  (plus the UAD plugins in it)'}")
    print("This lets programs run by that user change those plugins without a password."
          if args.action != "unshare" else "")
    if not confirm("Continue?", args):
        return 1
    acl = f"{user} allow read,write,delete,add_file,add_subdirectory,file_inherit,directory_inherit"
    failed = 0
    for path, recursive in targets:
        flag = ["-R"] if recursive else []
        if args.action == "own":
            ok = (sudo("chown", *flag, f"{user}:staff", str(path))
                  and sudo("chmod", *flag, "u+rwX,go+rX,go-w", str(path)))
        elif args.action == "unshare" and user not in acl_users(path):
            continue
        else:
            ok = sudo("chmod", *flag, "+a" if args.action == "share" else "-a", acl, str(path))
        failed += not ok
    print("Done." if not failed else f"{failed} folders or plugins could not be changed.")
    return 1 if failed else 0


# ---- downloads and links ----

def links():
    """[(text, what to open)], fitted to this Mac."""
    connect = Path("/Applications/UA Connect.app")
    mac = [int(n) for n in re.findall(r"\d+", platform.mac_ver()[0])[:2]] or [99]
    if connect.exists():
        latest = connect
    elif mac < [10, 15]:
        latest = ARCHIVES
    elif mac < [11]:
        latest = HELP + "40587082565268-UA-Connect-macOS-Catalina-10-15"
    else:
        latest = "https://www.uaudio.com/pages/download-ua-connect"
    apps = Path("/Applications") / UA
    uninstallers = [apps / "Uninstall Universal Audio Software.app",
                    apps / "Uninstall UAD DSP Plug-Ins and Drivers.app", connect]
    if [int(n) for n in (uad_version() or "0").split(".") if n] >= [12, 1]:
        uninstallers = [connect]  # 12.1 and later are removed by UA Connect
    result = [("Get the latest UAD Software", latest),
              ("Previous UAD Software versions", ARCHIVES),
              ("UAD release notes", HELP + "215270403-UAD-Version-History-Release-Notes")]
    result += [(f"Uninstall UAD Software (opens {u.stem})", u) for u in uninstallers if u.exists()][:1]
    return result + [("UAD Plugins Tool by Ryan Summer, which inspired this",
                      "https://shop.ryansummer.com/p/uad-plugins-tool/")]


def cmd_links(args):
    options = links()
    if args.number is None:
        for number, (text, target) in enumerate(options, 1):
            print(f"{number}) {text}\n   {target}")
        return 0
    if not 1 <= args.number <= len(options):
        sys.exit(f"Choose 1-{len(options)}")
    return subprocess.run(["open", str(options[args.number - 1][1])]).returncode


# ---- plugin picker ----

class Picker:
    """Full-screen checklist. handle() is the logic, run() draws it."""

    def __init__(self, choices, category, installed):
        self.choices, self.category, self.installed = dict(choices), category, installed
        self.original = dict(choices)
        self.filter, self.typing, self.leaving = "", False, False
        self.at = self.top = 0

    def rows(self):
        """[(is_header, text)]"""
        groups = defaultdict(list)
        for name in sorted(self.choices, key=str.lower):
            if self.filter.lower() in name.lower():
                groups[self.category.get(name) or "Other"].append(name)
        return [row for g in sorted(groups) for row in [(True, g), *((False, n) for n in groups[g])]]

    def selected(self):
        """The plugin under the cursor, or all listed plugins of the category under it."""
        rows = self.rows()
        if not rows:
            return []
        header, text = rows[self.at]
        if not header:
            return [text]
        return [t for h, t in rows if not h and (self.category.get(t) or "Other") == text]

    def handle(self, key, page=10):
        """Process one key. Returns True to save, False to cancel, None to go on."""
        if self.leaving:
            self.leaving = False
            return False if key in ("y", "Y") else None
        if self.typing:
            if key in ("\n", "\r", "KEY_ENTER"):
                self.typing = False
            elif key == "\x1b":
                self.typing, self.filter = False, ""
            elif key in ("\x7f", "\b", "KEY_BACKSPACE"):
                self.filter = self.filter[:-1]
            elif len(key) == 1 and key.isprintable():
                self.filter += key
            self.at = 0
            return None
        last = max(len(self.rows()) - 1, 0)
        steps = {"KEY_UP": -1, "KEY_DOWN": 1, "KEY_PPAGE": -page, "KEY_NPAGE": page, "KEY_HOME": -last, "KEY_END": last}
        if key in steps:
            self.at = min(max(self.at + steps[key], 0), last)
        elif key in ("k", "m", " "):
            names = self.selected()
            verb = {"k": "keep", "m": "move"}.get(key)
            if not verb:
                verb = "move" if any(self.choices[n] != "move" for n in names) else "keep"
            self.choices.update(dict.fromkeys(names, verb))
        elif key == "/":
            self.typing, self.filter, self.at = True, "", 0
        elif key == "\x1b" and self.filter:
            self.filter, self.at = "", 0
        elif key in ("\n", "\r", "KEY_ENTER", "s"):
            return True
        elif key == "q":
            if self.choices == self.original:
                return False
            self.leaving = True
        return None

    def run(self, screen):
        curses.curs_set(0)
        curses.use_default_colors()
        colors = {"keep": curses.COLOR_GREEN, "move": curses.COLOR_RED, "new": curses.COLOR_YELLOW}
        for number, color in enumerate(colors.values(), 1):
            curses.init_pair(number, color, -1)
        pair = {verb: number for number, verb in enumerate(colors, 1)}
        while True:
            height, width = screen.getmaxyx()
            page = max(height - 4, 1)
            rows = self.rows()
            self.top = min(max(self.top, self.at - page + 1), self.at)

            def put(y, text, style=0):
                if y < height:
                    screen.addnstr(y, 0, text, max(width - 1, 0), style)

            screen.erase()
            counts = list(self.choices.values())
            put(0, "Choose plugins   " + "   ".join(f"{counts.count(v)} {v}" for v in VERBS), curses.A_BOLD)
            for y, (header, text) in enumerate(rows[self.top:self.top + page], 2):
                style = curses.A_REVERSE if self.top + y - 2 == self.at else 0
                if header:
                    put(y, text, style | curses.A_BOLD)
                else:
                    verb = self.choices[text]
                    gone = "" if text in self.installed else "  (not installed)"
                    put(y, f"  {verb:<5} {text}{gone}", style | curses.color_pair(pair[verb]))
            if not rows:
                put(2, "Nothing matches.")
            if self.leaving:
                hint = "Discard your changes? y/n"
            elif self.typing:
                hint = f"Filter: {self.filter}_   (Enter: done, Esc: clear)"
            else:
                hint = "arrows  space: switch  k: keep  m: move  /: filter  Enter: save  q: cancel"
                hint += f"   [{self.filter}]" if self.filter else ""
            put(height - 1, hint, curses.A_BOLD)
            screen.refresh()
            try:
                key = screen.get_wch()
            except curses.error:
                continue
            if isinstance(key, int):
                key = curses.keyname(key).decode()
            result = self.handle(key, page)
            if result is not None:
                return result


# ---- guided menus ----

def ask(prompt):
    """One line of input. Empty means go back."""
    try:
        return input(f"\n{prompt}: ").strip()
    except EOFError:
        return ""


def ask_path(what):
    """A path dragged onto the window or typed, or chosen in Finder with "f"."""
    answer = ask(f"Drag {what} here and press Enter (f = choose in Finder, Enter = back)")
    if answer.lower() == "f":
        script = "POSIX path of (choose %s)" % ("file" if "script" in what else "folder")
        answer = subprocess.run(["osascript", "-e", script], capture_output=True, text=True).stdout.strip()
        return answer or None
    return dragged_path(answer)


def dragged_path(text):
    if not text:
        return None
    if os.path.exists(os.path.expanduser(text)):
        return os.path.expanduser(text)
    try:
        parts = shlex.split(text)
    except ValueError:
        parts = []
    if len(parts) != 1:
        print("Please give one path (a folder can hold many plugins).")
        return None
    return os.path.expanduser(parts[0])


def step(*argv):
    """Run a command the same way the command line does, but come back to the menu."""
    print()
    try:
        return main(list(argv))
    except SystemExit as e:
        if e.code:
            print(e.code)
    except KeyboardInterrupt:
        print("\nStopped. Anything already moved is in the backup; Restore puts it back.")
    return 1


def menu(title, options):
    """Show numbered options until the user goes back. options: [(text, function)]"""
    while True:
        print(f"\n{paint(title() if callable(title) else title, 1)}\n")
        for number, (text, _) in enumerate(options, 1):
            print(f"  {number}) {text}")
        answer = ask("Choose a number (Enter = back, q = quit)")
        if answer.lower() == "q":
            raise EOFError
        if not answer:
            return
        if answer.isdecimal() and 1 <= int(answer) <= len(options):
            options[int(answer) - 1][1]()
        elif "/" in answer:
            path = dragged_path(answer)
            if path:
                step("restore", "--from", path)
        else:
            print(f"Please choose 1-{len(options)}.")


def menu_restore():
    def named():
        found = backups_in(BACKUPS)
        names = sorted({i.name for _, items in found for i in items if i.kind != "PDF"}, key=str.lower)
        if not names:
            print(f"\nNo backups in {BACKUPS}")
            return
        print("\nIn your backups:\n" + "\n".join(f"  {n}" for n in names))
        name = ask("Plugin name, * works (Enter = back)")
        if name:
            step("restore", "--", name)

    def folder():
        path = ask_path("a folder or plugin")
        if path:
            step("restore", "--from", path)

    menu("Restore plugins", [
        ("Undo the last cleanup", lambda: step("restore")),
        ("Bring back a plugin by name", named),
        ("Copy from another folder or drive (old UAD_Backup folders work too)", folder),
    ])


def menu_permissions():
    def other():
        user = ask("User name (Enter = back)")
        if user:
            step("permissions", "own", f"--user={user}")

    step("permissions")
    me = getpass.getuser()
    menu("Permissions", [
        (f"Make {me} the owner (what UA's installer does)", lambda: step("permissions", "own")),
        (f"Also give {me} write access (Mac with several users)", lambda: step("permissions", "share")),
        (f"Remove {me}'s extra write access", lambda: step("permissions", "unshare")),
        ("Make another user the owner", other),
        ("Show the status again", lambda: step("permissions")),
    ])


def menu_import():
    path = ask_path("your old UAD_Plugins_Tool script")
    if path:
        step("import", "--", path)


def menu_links():
    menu("Downloads and links", [(text, lambda n=n: step("links", str(n))) for n, (text, _) in enumerate(links(), 1)])


def cmd_menu(args):
    if not sys.stdin.isatty():
        sys.exit("The menus need a terminal. Commands: uad.py --help")

    def title():
        items = scan(ROOT)
        choices = current_choices(items)
        installed = {i.name for i in items if i.kind != "PDF"}
        counts = {v: sum(choices[n] == v for n in installed) for v in VERBS}
        text = f"UAD Tidy   UAD Software {uad_version() or 'version unknown'}   {len(installed)} plugins installed\n"
        text += f"{counts['keep']} to keep, {counts['move']} to move, {counts['new']} undecided"
        return text + ("\nStart with 1 to choose what to keep." if counts["new"] else "")

    print("\n(You can also drag a folder of plugins here to restore it.)")
    try:
        menu(title, [
            ("Choose which plugins to keep", lambda: step("choose")),
            ("Preview cleanup (changes nothing)", lambda: step("plan")),
            ("Run cleanup", lambda: step("apply")),
            ("Find duplicates", lambda: step("duplicates")),
            ("Restore plugins", menu_restore),
            ("Permissions", menu_permissions),
            ("Import choices from UAD Plugins Tool", menu_import),
            ("Downloads and links", menu_links),
        ])
    except EOFError:
        pass  # q in any menu


def main(argv=None):
    parser = argparse.ArgumentParser(prog="uad.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    parser.set_defaults(function=cmd_menu)

    def add(name, function, text):
        p = sub.add_parser(name, help=text, description=text)
        p.set_defaults(function=function)
        return p

    add("scan", cmd_scan, "show what is installed")
    add("list", cmd_list, "list your choices")
    add("choose", cmd_choose, "choose keep/move in a full-screen list")
    add("edit", cmd_edit, "edit your choices as text in $EDITOR")
    for verb in ("keep", "move"):
        add(verb, cmd_mark, f"mark plugins as '{verb}' (moves nothing yet)").add_argument("plugin", nargs="+")
    add("import", cmd_import, "read choices from an old UAD_Plugins_Tool .command file").add_argument("script", type=Path)
    add("plan", cmd_apply, "show what apply would move").set_defaults(dry_run=True, yes=False)
    add("apply", cmd_apply, "move plugins marked 'move' to a new backup").set_defaults(dry_run=False)
    add("duplicates", cmd_duplicates, "find plugins installed twice, and move the extra copies")
    restore = add("restore", cmd_restore, "undo the last move, or bring back the named plugins")
    restore.add_argument("plugin", nargs="*")
    restore.add_argument("--from", dest="source", type=Path, metavar="PATH",
                         help="copy plugins from any folder to where UA installs them")
    permissions = add("permissions", cmd_permissions, "show or change who may write to the UAD folders")
    permissions.add_argument("action", nargs="?", default="status", choices=("status", "own", "share", "unshare"))
    permissions.add_argument("--user", help="default: you")
    add("links", cmd_links, "UAD downloads, release notes and uninstaller").add_argument("number", nargs="?", type=int)
    for name in ("plan", "apply", "duplicates", "restore"):
        sub.choices[name].add_argument("--backup", type=Path, default=BACKUPS, help="backup folder (default: %(default)s)")
    for name in ("duplicates", "restore"):
        sub.choices[name].add_argument("-n", "--dry-run", action="store_true", help="only show what would happen")
    for name in ("apply", "duplicates", "restore", "permissions"):
        sub.choices[name].add_argument("-y", "--yes", action="store_true", help="don't ask")
    args = parser.parse_args(argv)
    return args.function(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("\nStopped. Anything already moved is in the backup; 'uad.py restore' puts it back.")
