"""The access rules saved before a container got a host directory are put
back only on the files they were saved from: an entry the container turned
into a symbolic link, or replaced, or reached through a directory it swapped
for a link, is left alone, so a rollback never changes anything outside the
directory."""
import contextlib
import gzip
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import oci_acl_snapshot as snapshot  # noqa: E402
from test_install_rollback_late_failures import fake_setfacl  # noqa: E402


def listing(*paths, flags=b"-s-"):
    out = b""
    for path in paths:
        out += b"# file: " + os.fsencode(path) + b"\n# owner: 0\n# group: 0\n"
        out += b"# flags: " + flags + b"\nuser::rwx\ngroup::rwx\nother::rwx\n\n"
    return io.BytesIO(out)


class SavedRulesFollowNoLink(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp = Path(folder.name)
        self.source = self.temp / "share"
        self.outside = self.temp / "host"
        (self.source / "movies").mkdir(parents=True)
        (self.source / "movies" / "film.mkv").write_text("x")
        (self.source / "notes.txt").write_text("x")
        (self.source / "kept.txt").write_text("x")
        self.outside.mkdir()
        (self.outside / "film.mkv").write_text("host")
        self.saved = self.temp / "acl.gz"
        self.record = self.temp / "restored"
        self.setfacl = fake_setfacl(self.temp, self.record)
        entries = [self.source, self.source / "movies", self.source / "movies" / "film.mkv",
                   self.source / "notes.txt", self.source / "kept.txt"]
        self.assertEqual(snapshot.save(str(self.source), str(self.saved), listing(*entries)), 0)

    def restored_inodes(self):
        if not self.record.exists():
            return set()
        return {int(line.split()[1]) for line in self.record.read_text().splitlines()
                if line.startswith("inode ")}

    def test_unchanged_entries_get_their_rules_back_through_an_open_file(self):
        self.assertEqual(snapshot.restore(str(self.source), str(self.saved), str(self.setfacl)), 0)
        expected = {path.stat().st_ino for path in (self.source, self.source / "movies",
                                                    self.source / "movies" / "film.mkv",
                                                    self.source / "notes.txt", self.source / "kept.txt")}
        self.assertEqual(self.restored_inodes(), expected)
        text = self.record.read_text()
        self.assertNotIn(f"# file: {self.source}", text)
        self.assertIn("# file: " + snapshot.FD_PATH.format(""), text)
        self.assertNotIn("# owner:", text)
        self.assertNotIn("# identity:", text)

    def test_a_planted_link_or_a_replaced_file_is_left_alone(self):
        os.rename(self.source / "movies", self.source / "old")
        os.symlink(self.outside, self.source / "movies")
        os.unlink(self.source / "notes.txt")
        os.symlink(self.outside / "film.mkv", self.source / "notes.txt")
        os.unlink(self.source / "kept.txt")
        (self.source / "kept.txt").mkdir()
        notes = io.StringIO()
        with contextlib.redirect_stderr(notes):
            snapshot.restore(str(self.source), str(self.saved), str(self.setfacl))
        self.assertIn("kept.txt: replaced since its rules were saved", notes.getvalue())
        self.assertIn("4 saved entries", notes.getvalue())
        restored = self.restored_inodes()
        self.assertEqual(restored, {self.source.stat().st_ino})
        self.assertNotIn(self.outside.stat().st_ino, restored)
        self.assertNotIn((self.outside / "film.mkv").stat().st_ino, restored)

    def test_entries_outside_the_directory_are_never_saved_or_put_back(self):
        other = self.temp / "other.gz"
        self.assertEqual(snapshot.save(str(self.source), str(other),
                                       listing(self.outside, self.source / ".." / "host")), 1)
        with gzip.open(other, "rb") as saved:
            self.assertEqual(saved.read(), b"")
        planted = self.temp / "planted.gz"
        with gzip.open(planted, "wb") as out:
            out.write(b"# file: " + os.fsencode(self.outside) + b"\n# identity: 0 0 0 0 0\nuser::rwx\n\n")
        with contextlib.redirect_stderr(io.StringIO()):
            snapshot.restore(str(self.source), str(planted), str(self.setfacl))
        self.assertEqual(self.restored_inodes(), set())

    def test_names_are_unquoted_as_getfacl_writes_them(self):
        odd = self.source / "a b\\c"
        odd.write_text("x")
        quoted = os.fsencode(self.source) + b"/a b\\134c"
        data = b"# file: " + quoted + b"\nuser::rw-\ngroup::r--\nother::r--\n\n"
        self.assertEqual(snapshot.save(str(self.source), str(self.saved), io.BytesIO(data)), 0)
        self.assertEqual(snapshot.restore(str(self.source), str(self.saved), str(self.setfacl)), 0)
        self.assertEqual(self.restored_inodes(), {odd.stat().st_ino})


if __name__ == "__main__":
    unittest.main()
