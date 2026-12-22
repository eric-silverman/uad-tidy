"""Runs against a fake plugin folder: python3 test_uad.py"""
import contextlib, io, json, tempfile, unittest
from pathlib import Path
import uad

VST = "Library/Audio/Plug-Ins/VST/Universal Audio/"
AU = "Library/Audio/Plug-Ins/Components/"
DOC = "Applications/Universal Audio/Documentation/"


class Test(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        uad.ROOT, uad.CHOICES = self.tmp / "root", self.tmp / "conf/plugins.txt"
        uad.BACKUPS = self.tmp / "backup"
        for p in (AU + "UAD A.component", AU + "UAD B.component", AU + "uaudio_a.component",
                  VST + "EQ/UAD A.vst", VST + "UAD A.vst", VST + "UAD Mono/UAD A(m).vst", VST + "EQ/UAD B.vst"):
            (uad.ROOT / p / "Contents").mkdir(parents=True)
        (uad.ROOT / DOC).mkdir(parents=True)
        for n in ("A", "A Classic"):
            (uad.ROOT / DOC / f"{n} Manual.pdf").touch()
        m = uad.ROOT / uad.MANIFESTS / "UAD A"
        m.mkdir(parents=True)
        (m / "manifest.json").write_text(json.dumps({"primary_category": "EQ"}))
        (uad.ROOT / uad.MANIFESTS / "UAD A Classic").mkdir()
        (uad.ROOT / uad.MANIFESTS / "UAD A Classic/manifest.json").write_text("{}")
        self.before = self.tree()

    def tree(self):
        return sorted(str(p.relative_to(uad.ROOT)) for p in uad.ROOT.rglob("*"))

    def run_cli(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.status = uad.main(argv)
        return out.getvalue()

    def has(self, path):
        return (uad.ROOT / path).exists()

    def test_undecided_never_moves(self):
        self.run_cli("apply", "-y")
        self.assertEqual(self.tree(), self.before)

    def test_plan_changes_nothing(self):
        self.run_cli("move", "a")
        self.assertIn("UAD A", self.run_cli("plan"))
        self.assertEqual(self.tree(), self.before)

    def test_apply_then_restore_is_identical(self):
        self.run_cli("move", "UAD A")
        self.run_cli("apply", "-y")
        for gone in (AU + "UAD A.component", VST + "EQ/UAD A.vst", VST + "UAD A.vst",
                     VST + "UAD Mono/UAD A(m).vst", DOC + "A Manual.pdf"):
            self.assertFalse(self.has(gone), gone)
        for stays in (AU + "UAD B.component", AU + "uaudio_a.component", DOC + "A Classic Manual.pdf"):
            self.assertTrue(self.has(stays), stays)
        self.run_cli("restore", "-y")
        self.assertEqual(self.tree(), self.before)

    def test_restore_by_name_marks_keep_and_never_overwrites(self):
        self.run_cli("move", "*")
        self.run_cli("apply", "-y")
        (uad.ROOT / AU / "UAD A.component/reinstalled").mkdir(parents=True)
        self.assertIn("already installed", self.run_cli("restore", "-y", "a"))
        self.assertTrue(self.has(AU + "UAD A.component/reinstalled"))
        self.assertTrue(self.has(VST + "EQ/UAD A.vst"))
        self.assertFalse(self.has(AU + "UAD B.component"))
        self.assertEqual(uad.load_choices(), {"UAD A": "keep", "UAD B": "move"})

    def test_duplicates_keep_the_copy_in_its_category(self):
        self.run_cli("duplicates", "-y")
        self.assertTrue(self.has(VST + "EQ/UAD A.vst"))
        self.assertFalse(self.has(VST + "UAD A.vst"))

    def test_failed_move_is_reported(self):
        self.assertIn("already exists", uad.move(uad.ROOT / AU / "UAD A.component", uad.ROOT / AU / "UAD B.component"))

    def test_import(self):
        old = self.tmp / "old.command"
        old.write_bytes(b'x\r\nplugins=(\r\n#    "UAD A"\r\n    "UAD B"\r\n)\r\n"UAD C"\r\n')
        self.run_cli("import", str(old))
        self.assertEqual(uad.load_choices(), {"UAD A": "keep", "UAD B": "move"})

    def test_typo_in_choices_stops(self):
        uad.CHOICES.parent.mkdir()
        uad.CHOICES.write_text("mvoe UAD A\n")
        with self.assertRaises(SystemExit):
            self.run_cli("apply", "-y")

    def test_duplicate_rules(self):
        def extras(kind, *folders, name="UAD A", mono=False, category={"UAD A": "EQ"}):
            items = [uad.Item(kind, name, mono, Path(f) / "x") for f in folders]
            return [str(e.path.parent) for _, ex in uad.find_duplicates(items, category) for e in ex]
        ua = VST.rstrip("/")
        self.assertEqual(extras("VST", ua + "/EQ", ua + "/Other", ua), [ua + "/Other", ua])
        self.assertEqual(extras("VST", ua + "/Other", ua), [ua])          # not home, but in a category
        self.assertEqual(extras("VST", ua + "/X", ua + "/Y", ua, category={}), [ua])  # X or Y: unclear
        self.assertEqual(extras("AU", AU.rstrip("/"), AU + "Universal Audio"), [AU + "Universal Audio"])
        aax = "Library/Application Support/Avid/Audio/Plug-Ins"
        self.assertEqual(extras("AAX", aax, aax + "/Universal Audio"), [aax])

    def test_shared_manual_needs_all_its_plugins(self):
        pdf = uad.Item("PDF", "UAD MDWEQ5", False, Path("x"))
        names = {"UAD MDWEQ5-3B", "UAD MDWEQ5-5B", "UAD Other"}
        self.assertEqual(uad.to_move([pdf], {"UAD MDWEQ5-3B": "move"}, names), [])
        self.assertEqual(uad.to_move([pdf], {"UAD MDWEQ5-3B": "move", "UAD MDWEQ5-5B": "move"}, names), [pdf])
        self.assertEqual(uad.owners(uad.Item("PDF", "UAD UAD Plug-Ins", False, Path("x")), names), set())

    def test_restore_from_old_flat_backup(self):
        old = self.tmp / "UAD_Backup old"
        for p in ("VST/UAD A.vst", "VST_Mono/UAD A(m).vst", "Components/UAD C.component", "VST/Other.vst",
                  "VST3/UAD A.vst3", "VST3/UAD Z.vst3", "Duplicates/Library/UAD Z.vst3"):
            (old / p / "Contents").mkdir(parents=True)
        (old / "VST3/UAD Z.vst3/first").touch()
        before = sorted(old.rglob("*"))
        self.run_cli("restore", "-y", "--from", str(old))
        self.assertTrue(self.has("Library/Audio/Plug-Ins/VST3/Universal Audio/EQ/UAD A.vst3/Contents"))
        self.assertTrue(self.has("Library/Audio/Plug-Ins/VST3/Universal Audio/UAD Z.vst3/first"))
        self.assertTrue(self.has(AU + "UAD C.component"))
        self.assertFalse(any("Other" in p or "partial" in p for p in self.tree()))
        self.assertEqual(sorted(old.rglob("*")), before)
        self.assertEqual(uad.load_choices()["UAD C"], "keep")

    def test_picker(self):
        p = uad.Picker({"UAD A": "new", "UAD B": "keep", "UAD C": "new"}, {"UAD A": "EQ", "UAD B": "EQ"}, set())
        p.handle("m")                       # on the EQ header: the whole category
        self.assertEqual(p.choices, {"UAD A": "move", "UAD B": "move", "UAD C": "new"})
        p.handle("KEY_DOWN"); p.handle(" ")
        self.assertEqual(p.choices["UAD A"], "keep")
        for key in "/uad c\n":
            self.assertIsNone(p.handle(key))
        p.handle("m")                       # only what the filter shows
        self.assertEqual(p.choices, {"UAD A": "keep", "UAD B": "move", "UAD C": "move"})
        p.handle("\x1b")
        self.assertIsNone(p.handle("q"))     # unsaved changes: asks first
        self.assertIsNone(p.handle("n"))
        self.assertTrue(p.handle("\n"))

    def test_dragged_paths(self):
        path = self.tmp / "it's a folder"
        path.mkdir()
        for text in (str(path), str(path).replace(" ", "\\ ").replace("'", "\\'"), f'"{path}"'):
            self.assertEqual(uad.dragged_path(text), str(path))


if __name__ == "__main__":
    unittest.main()
